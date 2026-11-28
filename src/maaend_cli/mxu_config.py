"""MXU config loader (config/mxu-MaaEnd.json) and execution plan builder."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from maaend_cli.interface import InterfaceSpec

PRETASK_PREFIX = "__MXU_PRETASK__"


@dataclass
class PlannedPretask:
    name: str
    label: str
    exec_path: str
    args: list[str]
    options: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


@dataclass
class PlannedTask:
    name: str
    label: str
    entry: str
    pipeline_override: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


@dataclass
class ExecutionPlan:
    root: Path
    instance_name: str
    controller_name: str
    controller_spec: dict[str, Any]
    resource_name: str
    resource_spec: dict[str, Any]
    saved_device: dict[str, Any]
    pre_action_connect_delay_sec: float
    pretasks: list[PlannedPretask] = field(default_factory=list)
    tasks: list[PlannedTask] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class MxuConfig:
    path: Path
    raw: dict[str, Any]

    @classmethod
    def load(cls, root: Path, config_path: Path | None = None) -> MxuConfig:
        target = config_path or (root / "config" / "mxu-MaaEnd.json")
        if not target.is_file():
            raise FileNotFoundError(f"MXU config not found at {target}")
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        return cls(path=target, raw=raw)

    @property
    def settings(self) -> dict[str, Any]:
        val = self.raw.get("settings")
        return val if isinstance(val, dict) else {}

    @property
    def global_option_values(self) -> dict[str, Any]:
        val = self.raw.get("globalOptionValues")
        return val if isinstance(val, dict) else {}

    @property
    def instances(self) -> list[dict[str, Any]]:
        val = self.raw.get("instances")
        return val if isinstance(val, list) else []

    @property
    def proxy_url(self) -> str | None:
        proxy = self.settings.get("proxy")
        if isinstance(proxy, dict):
            url = str(proxy.get("url", "")).strip()
            return url or None
        return None

    def get_instance(self, name_or_id: str | None = None) -> dict[str, Any]:
        if not self.instances:
            raise ValueError(f"No instances configured in {self.path}")

        if name_or_id:
            for inst in self.instances:
                if inst.get("name") == name_or_id or inst.get("id") == name_or_id:
                    return inst
            avail = ", ".join(repr(i.get("name", i.get("id"))) for i in self.instances)
            raise KeyError(f"Instance {name_or_id!r} not found. Available: {avail}")

        last_id = self.raw.get("lastActiveInstanceId")
        if last_id:
            for inst in self.instances:
                if inst.get("id") == last_id:
                    return inst
        return self.instances[0]


def _parse_cli_opt_overrides(raw_opts: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Parse CLI `--opt Key=Value` overrides into raw option values.

    Supported formats:
      - `OptionName=Value` (for select/switch/single-input/checkbox comma-separated)
      - `OptionName.SubKey=Value` (for multi-input or hotkey options)
      - JSON literal values if starting with `{`, `[`, `true`, `false`, etc.
    """
    overrides: dict[str, Any] = {}
    for item in raw_opts:
        if "=" not in item:
            raise ValueError(f"Invalid --opt format {item!r}, expected Key=Value")
        key, val_str = item.split("=", 1)
        key = key.strip()
        val_str = val_str.strip()
        if not key:
            raise ValueError(f"Empty option name in {item!r}")

        parsed_val: Any = val_str
        if val_str.startswith(("{", "[")):
            try:
                parsed_val = json.loads(val_str)
            except json.JSONDecodeError:
                parsed_val = val_str

        if "." in key:
            opt_name, sub_key = key.split(".", 1)
            existing = overrides.setdefault(opt_name, {})
            if isinstance(existing, dict):
                existing[sub_key] = parsed_val
        else:
            overrides[key] = parsed_val
    return overrides


def _is_task_enabled_for_controller(task_entry: dict[str, Any], controller_name: str) -> bool:
    if not task_entry.get("enabled", False):
        return False
    by_ctrl = task_entry.get("enabledByController")
    if isinstance(by_ctrl, dict) and controller_name in by_ctrl:
        return bool(by_ctrl[controller_name])
    return True


def _strip_label_emoji(text: str) -> str:
    """Strip leading emoji / symbol / whitespace decoration from localized task labels."""
    return re.sub(r"^[^\w\u4e00-\u9fff]+", "", text).strip()


def _resolve_task_name_alias(spec: InterfaceSpec, query: str) -> str:
    """Resolve task name by exact name, case-insensitive name, or localized label."""
    if query.startswith(PRETASK_PREFIX):
        return query
    if query in spec.tasks or query in spec.pretasks:
        return query

    low = query.lower()
    for name in spec.tasks:
        if name.lower() == low:
            return name
    for name in spec.pretasks:
        if name.lower() == low:
            return f"{PRETASK_PREFIX}{name}"

    # Match by localized label (exact or without leading emoji, e.g. "拜访好友" -> "🤝拜访好友")
    q_clean = _strip_label_emoji(query)
    for name, tdef in spec.tasks.items():
        lbl = spec.label(tdef.get("label"))
        if lbl == query or (q_clean and _strip_label_emoji(lbl) == q_clean):
            return name
    for name, ptdef in spec.pretasks.items():
        lbl = spec.label(ptdef.get("label"))
        if lbl == query or (q_clean and _strip_label_emoji(lbl) == q_clean):
            return f"{PRETASK_PREFIX}{name}"

    return query


def build_execution_plan(
    spec: InterfaceSpec,
    mxu: MxuConfig,
    *,
    instance_name: str | None = None,
    only_tasks: list[str] | tuple[str, ...] = (),
    skip_tasks: list[str] | tuple[str, ...] = (),
    skip_pretasks: bool = False,
    opt_overrides: list[str] | tuple[str, ...] = (),
    controller_override: str | None = None,
    resource_override: str | None = None,
) -> ExecutionPlan:
    """Build a fully compiled ExecutionPlan from MXU config + CLI overrides."""
    inst = mxu.get_instance(instance_name)
    inst_label = str(inst.get("name") or inst.get("id") or "default")
    plan_warnings: list[str] = []

    controller_name = controller_override or str(inst.get("controllerName") or "").strip()
    if not controller_name:
        if "Win32-Front" in spec.controllers:
            controller_name = "Win32-Front"
        elif spec.controllers:
            controller_name = next(iter(spec.controllers))
        else:
            raise ValueError("No controller configured in instance or interface.json")
        plan_warnings.append(
            f"Instance '{inst_label}' has no controllerName set; defaulting to '{controller_name}'"
        )

    if controller_name not in spec.controllers:
        avail = ", ".join(spec.controllers.keys())
        raise KeyError(f"Controller '{controller_name}' not in interface.json. Available: {avail}")

    resource_name = resource_override or str(inst.get("resourceName") or "").strip()
    if not resource_name and spec.resources:
        resource_name = next(iter(spec.resources))
    if resource_name not in spec.resources:
        avail = ", ".join(spec.resources.keys())
        raise KeyError(f"Resource '{resource_name}' not in interface.json. Available: {avail}")

    cli_opts = _parse_cli_opt_overrides(opt_overrides)

    # Merge global options with CLI overrides
    global_vals = dict(mxu.global_option_values)
    for k, v in cli_opts.items():
        if k in spec.global_options:
            if isinstance(v, dict) and isinstance(global_vals.get(k), dict):
                merged = dict(global_vals[k])
                if "values" in merged and isinstance(merged["values"], dict):
                    merged["values"] = {**merged["values"], **v}
                else:
                    merged.update(v)
                global_vals[k] = merged
            else:
                global_vals[k] = v

    # Index instance's configured tasks so `--task Foo` can inherit saved optionValues
    inst_tasks: list[dict[str, Any]] = inst.get("tasks") or []
    saved_by_name: dict[str, dict[str, Any]] = {}
    for entry in inst_tasks:
        tname = entry.get("taskName")
        if tname and tname not in saved_by_name:
            saved_by_name[tname] = entry

    skip_resolved = {_resolve_task_name_alias(spec, s) for s in skip_tasks}
    skip_bare = {
        s[len(PRETASK_PREFIX) :] if s.startswith(PRETASK_PREFIX) else s for s in skip_resolved
    }

    selected_entries: list[tuple[str, dict[str, Any]]] = []
    if only_tasks:
        for raw_t in only_tasks:
            resolved = _resolve_task_name_alias(spec, raw_t)
            bare = resolved[len(PRETASK_PREFIX) :] if resolved.startswith(PRETASK_PREFIX) else resolved
            if resolved in skip_resolved or bare in skip_bare:
                continue
            saved_entry = saved_by_name.get(resolved) or saved_by_name.get(f"{PRETASK_PREFIX}{bare}")
            opt_vals = dict(saved_entry.get("optionValues") or {}) if saved_entry else {}
            if saved_entry and str(saved_entry.get("taskName", "")).startswith(PRETASK_PREFIX):
                resolved = str(saved_entry["taskName"])
            selected_entries.append((resolved, opt_vals))
    else:
        for entry in inst_tasks:
            tname = str(entry.get("taskName") or "")
            if not tname:
                continue
            if not _is_task_enabled_for_controller(entry, controller_name):
                continue
            bare = tname[len(PRETASK_PREFIX) :] if tname.startswith(PRETASK_PREFIX) else tname
            if tname in skip_resolved or bare in skip_bare:
                continue
            selected_entries.append((tname, dict(entry.get("optionValues") or {})))

    plan = ExecutionPlan(
        root=spec.root,
        instance_name=inst_label,
        controller_name=controller_name,
        controller_spec=spec.controllers[controller_name],
        resource_name=resource_name,
        resource_spec=spec.resources[resource_name],
        saved_device=dict(inst.get("savedDevice") or {}),
        pre_action_connect_delay_sec=float(mxu.settings.get("preActionConnectDelaySec", 5)),
        warnings=plan_warnings,
    )

    for task_name, opt_vals in selected_entries:
        # Apply CLI --opt overrides on top of saved task option values
        effective_opts = dict(opt_vals)
        for k, v in cli_opts.items():
            if isinstance(v, dict) and isinstance(effective_opts.get(k), dict):
                merged = dict(effective_opts[k])
                if "values" in merged and isinstance(merged["values"], dict):
                    merged["values"] = {**merged["values"], **v}
                else:
                    merged.update(v)
                effective_opts[k] = merged
            else:
                effective_opts[k] = v

        if task_name.startswith(PRETASK_PREFIX):
            if skip_pretasks:
                continue
            pt_name = task_name[len(PRETASK_PREFIX) :]
            if pt_name not in spec.pretasks:
                plan.warnings.append(
                    f"Pretask '{pt_name}' from MXU config not found in interface.json (skipped)"
                )
                continue
            pt_def, flat_opts, pt_warns = spec.compile_pretask_options(pt_name, effective_opts)
            allowed = pt_def.get("controller")
            if allowed and controller_name not in allowed:
                plan.warnings.append(
                    f"Pretask '{pt_name}' does not support controller '{controller_name}' (skipped)"
                )
                continue
            plan.pretasks.append(
                PlannedPretask(
                    name=pt_name,
                    label=spec.label(pt_def.get("label"), pt_name),
                    exec_path=str(pt_def.get("exec", "")),
                    args=[str(a) for a in pt_def.get("args", [])],
                    options=flat_opts,
                    warnings=pt_warns,
                )
            )
            continue

        if task_name not in spec.tasks:
            plan.warnings.append(
                f"Task '{task_name}' not found in interface.json (may have been renamed/removed after update; skipped)"
            )
            continue

        task_def = spec.tasks[task_name]
        allowed = task_def.get("controller")
        if allowed and controller_name not in allowed:
            plan.warnings.append(
                f"Task '{task_name}' does not support controller '{controller_name}' (skipped)"
            )
            continue

        entry_name, override, t_warns = spec.compile_task_override(
            task_name,
            task_option_values=effective_opts,
            global_option_values=global_vals,
            controller_name=controller_name,
        )
        plan.tasks.append(
            PlannedTask(
                name=task_name,
                label=spec.label(task_def.get("label"), task_name),
                entry=entry_name,
                pipeline_override=override,
                warnings=t_warns,
            )
        )

    return plan


def match_regex(pattern: str | None, text: str) -> bool:
    if not pattern:
        return True
    return re.search(pattern, text) is not None
