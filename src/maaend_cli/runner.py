"""MaaFramework execution engine: pretasks, controllers, resources, multi-agent, and Tasker."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maaend_cli import __version__
from maaend_cli.interface import InterfaceSpec
from maaend_cli.mxu_config import ExecutionPlan, PlannedPretask


@dataclass
class TaskResult:
    name: str
    label: str
    entry: str
    succeeded: bool
    elapsed_sec: float
    error: str | None = None


def _resolve_executable(root: Path, rel_exec: str) -> Path:
    base = root / rel_exec
    if os.name == "nt":
        for candidate in (base.with_suffix(".exe"), base):
            if candidate.is_file():
                return candidate
        return base.with_suffix(".exe")
    return base


def _build_pi_env(
    spec: InterfaceSpec,
    plan: ExecutionPlan,
    maafw_version: str = "",
) -> dict[str, str]:
    """Build subprocess environment with MaaFW DLL paths and PI v2.11.0 variables."""
    env = os.environ.copy()
    maafw_dir = spec.root / "maafw"
    agent_dir = spec.root / "agent"

    env["MAAFW_BINARY_PATH"] = str(maafw_dir)
    path_parts = [str(agent_dir), str(maafw_dir), env.get("PATH", "")]
    env["PATH"] = os.pathsep.join(p for p in path_parts if p)

    # PI v2.11.0 env vars consumed by go-service/pkg/pienv
    env["PI_INTERFACE_VERSION"] = f"v{spec.interface_version}.11.0"
    env["PI_CLIENT_NAME"] = "maaend-cli"
    env["PI_CLIENT_VERSION"] = __version__
    env["PI_CLIENT_LANGUAGE"] = "zh_cn"
    if maafw_version:
        env["PI_CLIENT_MAAFW_VERSION"] = maafw_version
    env["PI_VERSION"] = spec.version
    env["PI_USER_DATA_DIR"] = str(spec.root)
    env["PI_CONTROLLER"] = json.dumps(plan.controller_spec, ensure_ascii=False, separators=(",", ":"))
    env["PI_RESOURCE"] = json.dumps(plan.resource_spec, ensure_ascii=False, separators=(",", ":"))
    return env


def _spawn_options() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _terminate_process(proc: subprocess.Popen[Any], timeout: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except Exception:
            pass


def _resolve_enum_value(enum_cls: Any, name: str | None) -> Any:
    if not name or enum_cls is None:
        return None
    if hasattr(enum_cls, name):
        return getattr(enum_cls, name)
    low = name.lower()
    for attr in dir(enum_cls):
        if attr.lower() == low:
            return getattr(enum_cls, attr)
    return None


def _run_pretask(
    root: Path,
    pretask: PlannedPretask,
    env: dict[str, str],
    log_fn: Any,
) -> bool:
    exe = _resolve_executable(root, pretask.exec_path)
    if not exe.is_file():
        raise FileNotFoundError(f"Pretask executable not found: {exe}")

    opts_json = json.dumps(pretask.options, ensure_ascii=False, separators=(",", ":"))
    cmd = [str(exe), *pretask.args, opts_json]
    log_fn(f"[pretask] Running {pretask.name} ({pretask.label}): {exe.name} {' '.join(pretask.args)}")

    start = time.monotonic()
    completed = subprocess.run(cmd, cwd=str(root), env=env)
    elapsed = time.monotonic() - start
    if completed.returncode != 0:
        log_fn(f"[pretask] FAILED {pretask.name} (exit={completed.returncode}, {elapsed:.1f}s)")
        return False
    log_fn(f"[pretask] OK {pretask.name} ({elapsed:.1f}s)")
    return True


def _connect_win32_controller(
    plan: ExecutionPlan,
    window_title_override: str | None,
    log_fn: Any,
) -> Any:
    from maa.controller import Win32Controller
    from maa.define import MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum
    from maa.toolkit import Toolkit

    win32_cfg = plan.controller_spec.get("win32") or {}
    class_regex = win32_cfg.get("class_regex") or ""
    window_regex = window_title_override or win32_cfg.get("window_regex") or ""
    saved_window = str(plan.saved_device.get("windowName") or "").strip()

    windows = Toolkit.find_desktop_windows()
    matched = []
    for w in windows:
        w_class = getattr(w, "class_name", "") or ""
        w_name = getattr(w, "window_name", "") or ""
        if class_regex and not re.search(class_regex, w_class):
            continue
        if window_regex and not re.search(window_regex, w_name):
            continue
        matched.append(w)

    if not matched and saved_window and not window_title_override:
        for w in windows:
            w_name = getattr(w, "window_name", "") or ""
            if w_name == saved_window:
                matched.append(w)

    if not matched:
        raise RuntimeError(
            f"No matching Win32 window found (class_regex={class_regex!r}, window_regex={window_regex!r}). "
            "Ensure the game is running and not minimized, or run with pretask enabled."
        )

    target = matched[0]
    hwnd = getattr(target, "hwnd", None)
    log_fn(
        f"[controller] Win32 window matched: title={getattr(target, 'window_name', '')!r}, "
        f"class={getattr(target, 'class_name', '')!r}, hwnd={hwnd}"
    )

    kwargs: dict[str, Any] = {"hWnd": hwnd}
    sc = _resolve_enum_value(MaaWin32ScreencapMethodEnum, win32_cfg.get("screencap"))
    if sc is not None:
        kwargs["screencap_method"] = sc
    mouse = _resolve_enum_value(MaaWin32InputMethodEnum, win32_cfg.get("mouse"))
    if mouse is not None:
        kwargs["mouse_method"] = mouse
    keyboard = _resolve_enum_value(MaaWin32InputMethodEnum, win32_cfg.get("keyboard"))
    if keyboard is not None:
        kwargs["keyboard_method"] = keyboard

    controller = Win32Controller(**kwargs)
    job = controller.post_connection().wait()
    if not job.succeeded:
        raise RuntimeError(
            f"Failed to connect Win32 controller to hwnd={hwnd}. "
            "Note: Win32-Front requires Administrator privileges."
        )
    return controller


def _connect_adb_controller(
    plan: ExecutionPlan,
    adb_address_override: str | None,
    adb_path_override: str | None,
    log_fn: Any,
) -> Any:
    from maa.controller import AdbController
    from maa.toolkit import Toolkit

    adb_path = adb_path_override or str(plan.saved_device.get("adbPath") or "").strip()
    address = adb_address_override or str(plan.saved_device.get("address") or "").strip()
    extra_cfg = plan.saved_device.get("config") or {}

    if not address or not adb_path:
        devices = Toolkit.find_adb_devices()
        if devices:
            dev = None
            if address:
                dev = next((d for d in devices if d.address == address), None)
            dev = dev or devices[0]
            adb_path = adb_path or str(dev.adb_path)
            address = address or str(dev.address)
            if not extra_cfg and getattr(dev, "config", None):
                extra_cfg = dev.config

    if not adb_path:
        adb_path = shutil.which("adb") or ""
    if not adb_path or not address:
        raise RuntimeError(
            "ADB device/path not found. Pass --adb-address (and optionally --adb-path) or configure it in MXU."
        )

    log_fn(f"[controller] Connecting ADB: {address} (adb={adb_path})")
    adb_kwargs: dict[str, Any] = {
        "adb_path": adb_path,
        "address": address,
        "config": extra_cfg,
    }
    bundled_agent_bin = plan.root / "maafw" / "MaaAgentBinary"
    if bundled_agent_bin.is_dir():
        adb_kwargs["agent_path"] = str(bundled_agent_bin)

    controller = AdbController(**adb_kwargs)
    job = controller.post_connection().wait()
    if not job.succeeded:
        raise RuntimeError(f"Failed to connect ADB controller ({address})")
    return controller


def execute_plan(
    spec: InterfaceSpec,
    plan: ExecutionPlan,
    *,
    stop_on_error: bool = False,
    window_title_override: str | None = None,
    adb_address_override: str | None = None,
    adb_path_override: str | None = None,
    log_fn: Any = print,
) -> list[TaskResult]:
    """Execute a compiled ExecutionPlan using MaaEnd's native maafw DLLs and Agents."""
    maafw_dir = spec.root / "maafw"
    if not maafw_dir.is_dir():
        raise FileNotFoundError(f"MaaFramework binary directory not found: {maafw_dir}")

    # Ensure maafw Python binding loads MaaEnd's bundled DLLs rather than stale wheel DLLs
    os.environ["MAAFW_BINARY_PATH"] = str(maafw_dir)

    from maa.agent_client import AgentClient
    from maa.library import Library
    from maa.resource import Resource
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit

    Library.open(maafw_dir)
    maafw_ver = ""
    try:
        maafw_ver = str(Library.version())
    except Exception:
        pass

    # Initialize global options (debug log path etc.)
    Toolkit.init_option(str(spec.root))
    Tasker.set_log_dir(str(spec.root / "debug"))
    maa_opt_file = spec.root / "config" / "maa_option.json"
    if maa_opt_file.is_file():
        try:
            maa_opts = json.loads(maa_opt_file.read_text(encoding="utf-8-sig"))
            if "draw_quality" in maa_opts:
                Tasker.set_draw_quality(int(maa_opts["draw_quality"]))
            if "save_on_error" in maa_opts:
                Tasker.set_save_on_error(bool(maa_opts["save_on_error"]))
            if "save_draw" in maa_opts:
                Tasker.set_save_draw(bool(maa_opts["save_draw"]))
            if "stdout_level" in maa_opts:
                Tasker.set_stdout_level(int(maa_opts["stdout_level"]))
        except Exception:
            pass

    env = _build_pi_env(spec, plan, maafw_version=maafw_ver)

    # Phase 1: Run pretasks BEFORE connecting controller
    if plan.pretasks:
        for pt in plan.pretasks:
            ok = _run_pretask(spec.root, pt, env, log_fn)
            if not ok:
                raise RuntimeError(f"Pretask '{pt.name}' failed; aborting run.")
        if plan.pre_action_connect_delay_sec > 0 and plan.tasks:
            log_fn(f"[pretask] Waiting {plan.pre_action_connect_delay_sec:.0f}s before connecting controller...")
            time.sleep(plan.pre_action_connect_delay_sec)

    if not plan.tasks:
        log_fn("[runner] No pipeline tasks to execute.")
        return []

    agent_procs: list[subprocess.Popen[Any]] = []
    agent_clients: list[Any] = []
    results: list[TaskResult] = []

    try:
        # Phase 2: Connect controller
        ctrl_type = str(plan.controller_spec.get("type", "")).lower()
        if ctrl_type == "win32":
            controller = _connect_win32_controller(plan, window_title_override, log_fn)
        elif ctrl_type == "adb":
            controller = _connect_adb_controller(plan, adb_address_override, adb_path_override, log_fn)
        else:
            raise NotImplementedError(f"Controller type {ctrl_type!r} is not supported yet by maaend-cli.")

        # Phase 3: Load resources (base resource + controller attach_resource_path)
        resource = Resource()
        res_paths: list[str] = list(plan.resource_spec.get("path") or [])
        res_paths.extend(plan.controller_spec.get("attach_resource_path") or [])
        for rel_path in res_paths:
            full_path = (spec.root / rel_path).resolve()
            if not full_path.exists():
                log_fn(f"[resource] Warning: path does not exist, skipping: {full_path}")
                continue
            log_fn(f"[resource] Loading {rel_path}")
            job = resource.post_bundle(str(full_path)).wait()
            if not job.succeeded:
                raise RuntimeError(f"Failed to load resource bundle: {full_path}")

        # Phase 4: Start & bind all agents declared in interface.json
        for idx, agent_def in enumerate(spec.agents):
            child_exec = str(agent_def.get("child_exec") or "")
            if not child_exec:
                continue
            exe = _resolve_executable(spec.root, child_exec)
            if not exe.is_file():
                raise FileNotFoundError(f"Agent executable not found: {exe}")

            extra_args = [str(a) for a in (agent_def.get("child_args") or [])]
            agent_id = f"maaend_cli_{idx}_{os.getpid()}_{uuid.uuid4().hex[:8]}"
            cmd = [str(exe), *extra_args, agent_id]
            log_fn(f"[agent] Starting #{idx}: {exe.name} ({agent_id})")
            proc = subprocess.Popen(
                cmd,
                cwd=str(spec.root),
                env=env,
                **_spawn_options(),
            )
            agent_procs.append(proc)

            client = AgentClient(identifier=agent_id)
            client.bind(resource)
            # Retry connect briefly while child agent initializes socket
            connected = False
            for _ in range(25):
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"Agent #{idx} ({exe.name}) exited prematurely with code {proc.returncode}"
                    )
                if client.connect():
                    connected = True
                    break
                time.sleep(0.2)
            if not connected:
                raise RuntimeError(f"Failed to connect AgentClient #{idx} ({exe.name})")
            agent_clients.append(client)
            log_fn(f"[agent] Connected #{idx}: {exe.name}")

        # Phase 5: Bind Tasker, register Agent sinks, and execute tasks sequentially
        tasker = Tasker()
        tasker.bind(resource, controller)
        if not tasker.inited:
            raise RuntimeError("Tasker failed to initialize (check resource/controller binding).")

        for idx, client in enumerate(agent_clients):
            try:
                client.register_sink(resource, controller, tasker)
            except Exception as exc:
                log_fn(f"[agent] Warning: failed to register sink for agent #{idx}: {exc}")

        total = len(plan.tasks)
        for i, task in enumerate(plan.tasks, start=1):
            log_fn(f"[task {i}/{total}] Starting {task.name} ({task.label}) -> entry={task.entry}")
            start = time.monotonic()
            try:
                job = tasker.post_task(task.entry, task.pipeline_override).wait()
                elapsed = time.monotonic() - start
                succeeded = bool(job.succeeded)
                status = "OK" if succeeded else "FAILED"
                log_fn(f"[task {i}/{total}] {status} {task.name} ({elapsed:.1f}s)")
                results.append(
                    TaskResult(
                        name=task.name,
                        label=task.label,
                        entry=task.entry,
                        succeeded=succeeded,
                        elapsed_sec=elapsed,
                    )
                )
                if not succeeded and stop_on_error:
                    log_fn("[runner] --stop-on-error set; stopping remaining tasks.")
                    break
            except KeyboardInterrupt:
                log_fn("[runner] Interrupted by user; stopping Tasker...")
                try:
                    tasker.post_stop().wait()
                except Exception:
                    pass
                raise
            except Exception as exc:
                elapsed = time.monotonic() - start
                log_fn(f"[task {i}/{total}] ERROR {task.name}: {exc} ({elapsed:.1f}s)")
                results.append(
                    TaskResult(
                        name=task.name,
                        label=task.label,
                        entry=task.entry,
                        succeeded=False,
                        elapsed_sec=elapsed,
                        error=str(exc),
                    )
                )
                if stop_on_error:
                    break

        return results
    finally:
        for client in reversed(agent_clients):
            try:
                client.disconnect()
            except Exception:
                pass
        for proc in reversed(agent_procs):
            _terminate_process(proc)
