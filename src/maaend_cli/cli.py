"""Command-line interface for maaend-cli."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from maaend_cli.interface import InterfaceSpec
from maaend_cli.mxu_config import PRETASK_PREFIX, MxuConfig, build_execution_plan
from maaend_cli.runner import execute_plan
from maaend_cli.updater import (
    DEFAULT_REPO,
    download_and_update,
    fetch_release_info,
    read_local_version,
)


def _default_root() -> Path:
    """Default to parent of `MaaEnd-CLI/` if `interface.json` lives there, otherwise cwd."""
    pkg_parent = Path(__file__).resolve().parents[3]
    if (pkg_parent / "interface.json").is_file():
        return pkg_parent
    return Path.cwd()


def _resolve_proxy(cli_proxy: str | None, root: Path, config_path: Path | None) -> str | None:
    if cli_proxy is not None:
        return cli_proxy or None
    try:
        mxu = MxuConfig.load(root, config_path)
        return mxu.proxy_url
    except Exception:
        return None


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--root",
    type=click.Path(file_okay=False, path_type=Path),
    default=_default_root,
    show_default=True,
    help="MaaEnd installation directory containing interface.json.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override path to config/mxu-MaaEnd.json.",
)
@click.pass_context
def main(ctx: click.Context, root: Path, config_path: Path | None) -> None:
    """MaaEnd standalone CLI runner & updater (reuses MXU config and PI V2 interface.json)."""
    ctx.ensure_object(dict)
    ctx.obj["root"] = root.resolve()
    ctx.obj["config_path"] = config_path.resolve() if config_path else None


@main.command("instances")
@click.pass_context
def cmd_instances(ctx: click.Context) -> None:
    """List all instances defined in config/mxu-MaaEnd.json."""
    root: Path = ctx.obj["root"]
    mxu = MxuConfig.load(root, ctx.obj["config_path"])
    last_id = mxu.raw.get("lastActiveInstanceId")

    for inst in mxu.instances:
        mark = "*" if inst.get("id") == last_id else " "
        name = inst.get("name", "<unnamed>")
        ctrl = inst.get("controllerName") or "<unset>"
        res = inst.get("resourceName") or "<unset>"
        tasks = inst.get("tasks") or []
        enabled = sum(1 for t in tasks if t.get("enabled"))
        click.echo(f"{mark} {name:<12}  id={inst.get('id')}  ctrl={ctrl:<12}  res={res}  tasks={enabled}/{len(tasks)}")


@main.command("tasks")
@click.option("-i", "--instance", "instance_name", default=None, help="MXU instance name or id.")
@click.option("--all", "show_all", is_flag=True, help="List all tasks declared in interface.json.")
@click.pass_context
def cmd_tasks(ctx: click.Context, instance_name: str | None, show_all: bool) -> None:
    """List tasks in an MXU instance (or all available tasks in interface.json)."""
    root: Path = ctx.obj["root"]
    spec = InterfaceSpec.load(root)

    if show_all:
        click.echo(f"MaaEnd {spec.version} — Pretasks ({len(spec.pretasks)}):")
        for name, pt in spec.pretasks.items():
            click.echo(f"  [pretask] {name:<28} {spec.label(pt.get('label'))}")
        click.echo(f"\nMaaEnd {spec.version} — Tasks ({len(spec.tasks)}):")
        for name, t in spec.tasks.items():
            click.echo(f"  {name:<30} entry={t.get('entry'):<34} {spec.label(t.get('label'))}")
        return

    mxu = MxuConfig.load(root, ctx.obj["config_path"])
    inst = mxu.get_instance(instance_name)
    ctrl = inst.get("controllerName") or "<unset>"
    click.echo(f"Instance: {inst.get('name')} (controller={ctrl}, resource={inst.get('resourceName')})")
    for entry in inst.get("tasks") or []:
        tname = str(entry.get("taskName") or "")
        enabled = bool(entry.get("enabled"))
        by_ctrl = entry.get("enabledByController") or {}
        if ctrl in by_ctrl:
            enabled = enabled and bool(by_ctrl[ctrl])
        flag = "ON " if enabled else "OFF"
        if tname.startswith(PRETASK_PREFIX):
            pt_name = tname[len(PRETASK_PREFIX) :]
            pt_def = spec.pretasks.get(pt_name, {})
            lbl = spec.label(pt_def.get("label"), pt_name)
            click.echo(f"  [{flag}] (pretask) {pt_name:<26} {lbl}")
        else:
            t_def = spec.tasks.get(tname, {})
            lbl = spec.label(t_def.get("label"), tname)
            click.echo(f"  [{flag}] {tname:<36} {lbl}")


def _print_plan(plan, dump_override: bool = False) -> None:
    click.echo(
        f"Plan: instance={plan.instance_name!r}, controller={plan.controller_name!r}, "
        f"resource={plan.resource_name!r}"
    )
    for w in plan.warnings:
        click.echo(f"  [WARN] {w}", err=True)

    if plan.pretasks:
        click.echo(f"Pretasks ({len(plan.pretasks)}):")
        for idx, pt in enumerate(plan.pretasks, start=1):
            click.echo(f"  {idx}. {pt.name} ({pt.label}) -> {pt.exec_path} {' '.join(pt.args)}")
            if dump_override:
                click.echo(f"     options: {json.dumps(pt.options, ensure_ascii=False)}")
            for w in pt.warnings:
                click.echo(f"     [WARN] {w}", err=True)

    click.echo(f"Tasks ({len(plan.tasks)}):")
    for idx, t in enumerate(plan.tasks, start=1):
        ov_len = len(json.dumps(t.pipeline_override, ensure_ascii=False))
        click.echo(f"  {idx:2d}. {t.name:<28} ({t.label}) -> entry={t.entry} [override={ov_len}B]")
        if dump_override:
            click.echo(json.dumps(t.pipeline_override, ensure_ascii=False, indent=2))
        for w in t.warnings:
            click.echo(f"      [WARN] {w}", err=True)


@main.command("plan")
@click.option("-i", "--instance", "instance_name", default=None, help="MXU instance name or id.")
@click.option(
    "-t",
    "--task",
    "only_tasks",
    multiple=True,
    help="Override task list: run only these task names/labels (repeatable).",
)
@click.option("--skip-task", "skip_tasks", multiple=True, help="Skip specific task(s) (repeatable).")
@click.option("--skip-pretask", is_flag=True, help="Skip pretasks (e.g. LaunchGamePC).")
@click.option("--opt", "opt_overrides", multiple=True, help="Override option value: Key=Value (repeatable).")
@click.option("--controller", default=None, help="Override controller name.")
@click.option("--resource", default=None, help="Override resource name.")
@click.option("--dump-override", is_flag=True, help="Print compiled pipeline_override JSON.")
@click.pass_context
def cmd_plan(
    ctx: click.Context,
    instance_name: str | None,
    only_tasks: tuple[str, ...],
    skip_tasks: tuple[str, ...],
    skip_pretask: bool,
    opt_overrides: tuple[str, ...],
    controller: str | None,
    resource: str | None,
    dump_override: bool,
) -> None:
    """Compile and preview the execution plan without running MaaFramework."""
    root: Path = ctx.obj["root"]
    spec = InterfaceSpec.load(root)
    mxu = MxuConfig.load(root, ctx.obj["config_path"])
    plan = build_execution_plan(
        spec,
        mxu,
        instance_name=instance_name,
        only_tasks=only_tasks,
        skip_tasks=skip_tasks,
        skip_pretasks=skip_pretask,
        opt_overrides=opt_overrides,
        controller_override=controller,
        resource_override=resource,
    )
    _print_plan(plan, dump_override=dump_override)


@main.command("run")
@click.option("-i", "--instance", "instance_name", default=None, help="MXU instance name or id.")
@click.option(
    "-t",
    "--task",
    "only_tasks",
    multiple=True,
    help="Override task list: run only these task names/labels (repeatable).",
)
@click.option("--skip-task", "skip_tasks", multiple=True, help="Skip specific task(s) (repeatable).")
@click.option("--skip-pretask", is_flag=True, help="Skip pretasks (e.g. when game is already open).")
@click.option("--opt", "opt_overrides", multiple=True, help="Override option value: Key=Value (repeatable).")
@click.option("--controller", default=None, help="Override controller name (e.g. Win32-Front, ADB).")
@click.option("--resource", default=None, help="Override resource name.")
@click.option("--window-title", default=None, help="Override Win32 window title regex.")
@click.option("--adb-address", default=None, help="Override ADB device address.")
@click.option("--adb-path", default=None, help="Override adb executable path.")
@click.option("--stop-on-error", is_flag=True, help="Stop immediately if any task fails.")
@click.option("--dry-run", is_flag=True, help="Preview plan without connecting or running tasks.")
@click.pass_context
def cmd_run(
    ctx: click.Context,
    instance_name: str | None,
    only_tasks: tuple[str, ...],
    skip_tasks: tuple[str, ...],
    skip_pretask: bool,
    opt_overrides: tuple[str, ...],
    controller: str | None,
    resource: str | None,
    window_title: str | None,
    adb_address: str | None,
    adb_path: str | None,
    stop_on_error: bool,
    dry_run: bool,
) -> None:
    """Run MaaEnd tasks using MXU config and CLI overrides."""
    root: Path = ctx.obj["root"]
    spec = InterfaceSpec.load(root)
    mxu = MxuConfig.load(root, ctx.obj["config_path"])
    plan = build_execution_plan(
        spec,
        mxu,
        instance_name=instance_name,
        only_tasks=only_tasks,
        skip_tasks=skip_tasks,
        skip_pretasks=skip_pretask,
        opt_overrides=opt_overrides,
        controller_override=controller,
        resource_override=resource,
    )

    _print_plan(plan, dump_override=False)
    if dry_run:
        return

    results = execute_plan(
        spec,
        plan,
        stop_on_error=stop_on_error,
        window_title_override=window_title,
        adb_address_override=adb_address,
        adb_path_override=adb_path,
        log_fn=click.echo,
    )

    failed = [r for r in results if not r.succeeded]
    ok_count = len(results) - len(failed)
    click.echo(f"\nSummary: {ok_count}/{len(results)} tasks succeeded.")
    if failed:
        for r in failed:
            detail = f" ({r.error})" if r.error else ""
            click.echo(f"  FAILED: {r.name} ({r.label}){detail}", err=True)
        sys.exit(1)


@main.command("update")
@click.option("--check", "check_only", is_flag=True, help="Only check for a newer release.")
@click.option("--tag", default=None, help="Install a specific release tag (e.g. v3.2.0).")
@click.option("--prerelease", is_flag=True, help="Include prerelease versions.")
@click.option("--repo", default=DEFAULT_REPO, show_default=True, help="GitHub repository (owner/name).")
@click.option(
    "--proxy",
    default=None,
    help="HTTP/SOCKS proxy URL (defaults to settings.proxy.url in config/mxu-MaaEnd.json).",
)
@click.option("--no-proxy", is_flag=True, help="Disable proxy even if configured in MXU.")
@click.option("--force", is_flag=True, help="Re-download and apply even if version matches.")
@click.option(
    "--force-kill",
    is_flag=True,
    help="Terminate running MaaEnd / Agent processes inside --root before updating.",
)
@click.option("--dry-run", is_flag=True, help="Download and verify archive without writing files.")
@click.pass_context
def cmd_update(
    ctx: click.Context,
    check_only: bool,
    tag: str | None,
    prerelease: bool,
    repo: str,
    proxy: str | None,
    no_proxy: bool,
    force: bool,
    force_kill: bool,
    dry_run: bool,
) -> None:
    """Check and update MaaEnd release files from GitHub Releases (preserves config/, debug/, MaaEnd-CLI/)."""
    root: Path = ctx.obj["root"]
    local_ver = read_local_version(root)
    proxy_url = None if no_proxy else _resolve_proxy(proxy, root, ctx.obj["config_path"])

    click.echo(f"Local MaaEnd version: {local_ver}")
    if proxy_url:
        click.echo(f"Using proxy: {proxy_url}")

    rel = fetch_release_info(
        repo=repo,
        tag=tag,
        include_prerelease=prerelease,
        proxy_url=proxy_url,
    )
    click.echo(f"Remote release: {rel.tag} ({rel.asset_name})")

    if local_ver == rel.tag and not force and not tag:
        click.echo("Already up to date.")
        return

    if check_only:
        click.echo(f"Update available: {local_ver} -> {rel.tag} ({rel.html_url})")
        return

    download_and_update(
        root,
        rel,
        proxy_url=proxy_url,
        force_kill=force_kill,
        dry_run=dry_run,
        log_fn=click.echo,
    )
    new_ver = read_local_version(root)
    click.echo(f"Update complete. Current version: {new_ver}")


if __name__ == "__main__":
    main()
