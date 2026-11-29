"""Self-updater for MaaEnd release files from GitHub Releases."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from maaend_cli.jsonc import load_jsonc

DEFAULT_REPO = "MaaEnd/MaaEnd"
GITHUB_API_BASE = "https://api.github.com"

# Top-level directories/files that MUST NEVER be overwritten or deleted by an update.
PROTECTED_TOP_LEVEL = {
    "config",
    "debug",
    "cache",
    "cli",
    "maaend-cli",
    "maaend",  # source git repo if present (case-insensitive on Windows)
    "agents.md",
    "essenceinventory.json",
    "essenceplan.html",
}


@dataclass
class ReleaseInfo:
    tag: str
    name: str
    prerelease: bool
    html_url: str
    asset_name: str
    asset_url: str
    asset_size: int


def detect_platform_arch() -> tuple[str, str]:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "windows":
        os_key = "win"
    elif sys_name == "darwin":
        os_key = "macos"
    else:
        os_key = "linux"

    if machine in ("amd64", "x86_64", "x64"):
        arch_key = "x86_64"
    elif machine in ("arm64", "aarch64"):
        arch_key = "aarch64"
    else:
        arch_key = machine
    return os_key, arch_key


def read_local_version(root: Path) -> str:
    iface = root / "interface.json"
    if not iface.is_file():
        return "unknown"
    try:
        data = load_jsonc(iface)
        return str(data.get("version") or "unknown")
    except Exception:
        return "unknown"


def _make_proxies(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "maaend-cli",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_release_info(
    *,
    repo: str = DEFAULT_REPO,
    tag: str | None = None,
    include_prerelease: bool = False,
    proxy_url: str | None = None,
    timeout: float = 30.0,
) -> ReleaseInfo:
    """Query GitHub Releases API and locate the matching platform archive asset."""
    proxies = _make_proxies(proxy_url)
    headers = _github_headers()

    if tag:
        url = f"{GITHUB_API_BASE}/repos/{repo}/releases/tags/{tag}"
        resp = requests.get(url, headers=headers, proxies=proxies, timeout=timeout)
        resp.raise_for_status()
        rel = resp.json()
    elif include_prerelease:
        url = f"{GITHUB_API_BASE}/repos/{repo}/releases?per_page=10"
        resp = requests.get(url, headers=headers, proxies=proxies, timeout=timeout)
        resp.raise_for_status()
        releases = [r for r in resp.json() if not r.get("draft")]
        if not releases:
            raise RuntimeError(f"No releases found in {repo}")
        rel = releases[0]
    else:
        url = f"{GITHUB_API_BASE}/repos/{repo}/releases/latest"
        resp = requests.get(url, headers=headers, proxies=proxies, timeout=timeout)
        resp.raise_for_status()
        rel = resp.json()

    os_key, arch_key = detect_platform_arch()
    ext = ".zip" if os_key == "win" else (".tar.gz" if os_key == "linux" else ".dmg")
    prefix = f"MaaEnd-{os_key}-{arch_key}-"

    assets = rel.get("assets") or []
    matched = None
    for a in assets:
        aname = str(a.get("name") or "")
        if aname.startswith(prefix) and aname.endswith(ext) and "pdb" not in aname.lower():
            matched = a
            break

    if matched is None:
        avail = ", ".join(str(a.get("name")) for a in assets)
        raise RuntimeError(
            f"No release asset matching '{prefix}*{ext}' in {rel.get('tag_name')}. Available: {avail}"
        )

    return ReleaseInfo(
        tag=str(rel.get("tag_name") or ""),
        name=str(rel.get("name") or rel.get("tag_name") or ""),
        prerelease=bool(rel.get("prerelease", False)),
        html_url=str(rel.get("html_url") or ""),
        asset_name=str(matched["name"]),
        asset_url=str(matched["browser_download_url"]),
        asset_size=int(matched.get("size") or 0),
    )


def find_locking_processes(root: Path) -> list[tuple[int, str]]:
    """Return running MaaEnd / agent processes executing from inside `root` (Windows)."""
    if os.name != "nt":
        return []
    root_norm = str(root.resolve()).lower()
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.ExecutablePath -and $_.Name -in @('MaaEnd.exe','go-service.exe','cpp-algo.exe','cloud-shell.exe') } | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.Name)|$($_.ExecutablePath)\" }"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return []

    found: list[tuple[int, str]] = []
    for line in completed.stdout.splitlines():
        parts = line.strip().split("|", 2)
        if len(parts) != 3:
            continue
        pid_str, name, exe_path = parts
        if exe_path.lower().startswith(root_norm):
            try:
                found.append((int(pid_str), name))
            except ValueError:
                pass
    return found


def stop_processes(procs: list[tuple[int, str]]) -> None:
    if os.name != "nt":
        return
    for pid, _ in procs:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=10,
        )


def is_protected_path(rel_path: str) -> bool:
    """Return True if an archive member path targets a protected user/CLI directory."""
    parts = Path(rel_path).parts
    if not parts:
        return True
    first = parts[0].lower()
    if first in PROTECTED_TOP_LEVEL:
        return True
    if ".." in parts:
        return True
    return False


def extract_release_zip(
    zip_path: Path,
    root: Path,
    *,
    dry_run: bool = False,
    log_fn: Any = print,
) -> tuple[int, int]:
    """Safely extract a MaaEnd Windows release ZIP into `root`, skipping protected paths.

    Returns `(extracted_count, skipped_count)`.
    """
    extracted = 0
    skipped = 0
    root_resolved = root.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        # Verify archive integrity before touching destination
        bad = zf.testzip()
        if bad is not None:
            raise zipfile.BadZipFile(f"Corrupted file in release zip: {bad}")

        members = zf.infolist()
        # Handle archives that wrap everything in a single top-level directory (e.g. MaaEnd-win-x86_64/)
        top_dirs = {Path(m.filename).parts[0] for m in members if Path(m.filename).parts}
        strip_prefix: str | None = None
        if len(top_dirs) == 1:
            sole = next(iter(top_dirs))
            if any(m.filename == f"{sole}/interface.json" for m in members):
                strip_prefix = sole

        for member in members:
            rel = member.filename.replace("\\", "/").lstrip("/")
            if strip_prefix and rel.startswith(strip_prefix + "/"):
                rel = rel[len(strip_prefix) + 1 :]
            if not rel or rel.endswith("/"):
                continue

            if is_protected_path(rel):
                skipped += 1
                continue

            dest = (root_resolved / rel).resolve()
            if not dest.is_relative_to(root_resolved):
                raise PermissionError(f"Zip slip detected: {member.filename}")

            if dry_run:
                extracted += 1
                continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted += 1

    log_fn(
        f"[update] {'[dry-run] Would extract' if dry_run else 'Extracted'} "
        f"{extracted} files (skipped {skipped} protected entries)."
    )
    return extracted, skipped


def download_and_update(
    root: Path,
    release: ReleaseInfo,
    *,
    proxy_url: str | None = None,
    force_kill: bool = False,
    dry_run: bool = False,
    log_fn: Any = print,
) -> tuple[int, int]:
    """Download release archive and apply update into `root`."""
    if not release.asset_name.endswith(".zip"):
        raise NotImplementedError(
            f"Automatic extraction currently supports Windows .zip assets (got {release.asset_name})"
        )

    locking = find_locking_processes(root)
    if locking and not dry_run:
        desc = ", ".join(f"{name}(PID={pid})" for pid, name in locking)
        if force_kill:
            log_fn(f"[update] Stopping running processes: {desc}")
            stop_processes(locking)
        else:
            raise RuntimeError(
                f"Cannot overwrite binaries while running: {desc}. "
                "Close MaaEnd first or pass --force-kill."
            )

    proxies = _make_proxies(proxy_url)
    headers = _github_headers()

    with tempfile.TemporaryDirectory(prefix="maaend_update_") as tmpdir:
        zip_path = Path(tmpdir) / release.asset_name
        size_mb = release.asset_size / (1024 * 1024) if release.asset_size else 0
        log_fn(f"[update] Downloading {release.asset_name} ({size_mb:.1f} MB)...")

        with requests.get(
            release.asset_url,
            headers=headers,
            proxies=proxies,
            stream=True,
            timeout=60.0,
        ) as resp:
            resp.raise_for_status()
            downloaded = 0
            next_mark = 10
            with zip_path.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    if release.asset_size > 0:
                        pct = int(downloaded * 100 / release.asset_size)
                        if pct >= next_mark:
                            log_fn(f"[update]   ... {pct}%")
                            next_mark += 10

        log_fn(f"[update] Download complete. Verifying and extracting into {root}...")
        return extract_release_zip(zip_path, root, dry_run=dry_run, log_fn=log_fn)
