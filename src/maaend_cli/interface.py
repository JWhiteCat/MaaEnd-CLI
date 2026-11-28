"""Project Interface V2 loader and pipeline_override compiler."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from maaend_cli.jsonc import load_jsonc

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?)\}")

# Windows Virtual-Key (VK) mapping used by MaaFramework Win32/Linux(use_win32_vk_code) controllers.
_VK_MAP: dict[str, int] = {
    "BACKSPACE": 0x08,
    "BS": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "SHIFT": 0x10,
    "CTRL": 0x11,
    "CONTROL": 0x11,
    "ALT": 0x12,
    "MENU": 0x12,
    "PAUSE": 0x13,
    "CAPSLOCK": 0x14,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PAGEUP": 0x21,
    "PGUP": 0x21,
    "PAGEDOWN": 0x22,
    "PGDN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "ARROWLEFT": 0x25,
    "UP": 0x26,
    "ARROWUP": 0x26,
    "RIGHT": 0x27,
    "ARROWRIGHT": 0x27,
    "DOWN": 0x28,
    "ARROWDOWN": 0x28,
    "INSERT": 0x2D,
    "INS": 0x2D,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "LSHIFT": 0xA0,
    "RSHIFT": 0xA1,
    "LCTRL": 0xA2,
    "RCTRL": 0xA3,
    "LALT": 0xA4,
    "RALT": 0xA5,
    "SEMICOLON": 0xBA,
    ";": 0xBA,
    "EQUAL": 0xBB,
    "=": 0xBB,
    "COMMA": 0xBC,
    ",": 0xBC,
    "MINUS": 0xBD,
    "-": 0xBD,
    "PERIOD": 0xBE,
    ".": 0xBE,
    "SLASH": 0xBF,
    "/": 0xBF,
    "BACKQUOTE": 0xC0,
    "`": 0xC0,
    "~": 0xC0,
    "BRACKETLEFT": 0xDB,
    "[": 0xDB,
    "BACKSLASH": 0xDC,
    "\\": 0xDC,
    "BRACKETRIGHT": 0xDD,
    "]": 0xDD,
    "QUOTE": 0xDE,
    "'": 0xDE,
}
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _VK_MAP[_ch] = ord(_ch)
for _d in "0123456789":
    _VK_MAP[_d] = ord(_d)
for _fn in range(1, 25):
    _VK_MAP[f"F{_fn}"] = 0x6F + _fn
for _num in range(10):
    _VK_MAP[f"NUMPAD{_num}"] = 0x60 + _num


def key_name_to_vk(key: str | int) -> int:
    """Convert a hotkey key name (e.g. 'R', 'F1', 'Space', 'KeyR', 'Digit1') to Win32 VK code."""
    if isinstance(key, int):
        return key
    raw = str(key).strip()
    if raw.isdigit() and len(raw) > 1:
        return int(raw)
    # Handle combo strings like "Ctrl+R" -> take primary (last) key
    if "+" in raw and raw != "+":
        raw = raw.split("+")[-1].strip()
    upper = raw.upper()
    if upper.startswith("KEY") and len(upper) == 4:
        upper = upper[3:]
    elif upper.startswith("DIGIT") and len(upper) == 6:
        upper = upper[5:]
    if upper in _VK_MAP:
        return _VK_MAP[upper]
    raise ValueError(f"Unsupported hotkey key name: {key!r}")


def deep_merge(target: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge pipeline_override dictionaries (dicts merge recursively, other types replace)."""
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(target.get(key), dict):
            deep_merge(target[key], val)
        else:
            target[key] = copy.deepcopy(val)
    return target


def _coerce_pipeline_value(raw_val: Any, pipeline_type: str | None) -> Any:
    if pipeline_type == "int":
        if isinstance(raw_val, bool):
            return int(raw_val)
        return int(str(raw_val).strip())
    if pipeline_type == "float":
        return float(str(raw_val).strip())
    if pipeline_type == "bool":
        if isinstance(raw_val, bool):
            return raw_val
        s = str(raw_val).strip().lower()
        return s in ("1", "true", "yes", "on")
    if pipeline_type == "string":
        return str(raw_val)
    return raw_val


def _substitute_placeholders(obj: Any, replacements: dict[str, Any]) -> Any:
    """Replace `{Name}` or `{Name.primary}` placeholders in a pipeline_override tree.

    If a string value is an exact placeholder match (`"{Name}"`), preserve the typed value
    (e.g. int/bool/float). If embedded in a larger string (e.g. `"{A} < {B}"`), interpolate as text.
    Placeholders not present in `replacements` are preserved verbatim (e.g. runtime OCR variables).
    """
    if isinstance(obj, dict):
        return {k: _substitute_placeholders(v, replacements) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_placeholders(v, replacements) for v in obj]
    if isinstance(obj, str):
        full = _PLACEHOLDER_RE.fullmatch(obj)
        if full:
            key = full.group(1)
            if key in replacements:
                return copy.deepcopy(replacements[key])
            return obj

        def _repl(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in replacements:
                return str(replacements[key])
            return match.group(0)

        return _PLACEHOLDER_RE.sub(_repl, obj)
    return copy.deepcopy(obj)


@dataclass
class InterfaceSpec:
    """Loaded MaaFramework Project Interface V2 specification."""

    root: Path
    raw: dict[str, Any]
    version: str
    interface_version: int
    name: str
    controllers: dict[str, dict[str, Any]] = field(default_factory=dict)
    resources: dict[str, dict[str, Any]] = field(default_factory=dict)
    agents: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    pretasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    global_options: list[str] = field(default_factory=list)
    locales: dict[str, str] = field(default_factory=dict)

    def label(self, text: str | None, fallback: str = "") -> str:
        if not text:
            return fallback
        if text.startswith("$"):
            return self.locales.get(text[1:], fallback or text)
        return text

    @classmethod
    def load(cls, root: Path, language: str = "zh_cn") -> InterfaceSpec:
        iface_path = root / "interface.json"
        if not iface_path.is_file():
            raise FileNotFoundError(f"interface.json not found at {iface_path}")

        raw = load_jsonc(iface_path)
        spec = cls(
            root=root,
            raw=raw,
            version=str(raw.get("version", "")),
            interface_version=int(raw.get("interface_version", 2)),
            name=str(raw.get("name", "MaaEnd")),
        )

        # Load locales for human-readable CLI output
        lang_map = raw.get("languages", {})
        lang_rel = lang_map.get(language) or next(iter(lang_map.values()), None)
        if lang_rel:
            lang_file = root / lang_rel
            if lang_file.is_file():
                try:
                    loaded_loc = load_jsonc(lang_file)
                    if isinstance(loaded_loc, dict):
                        spec.locales = {str(k): str(v) for k, v in loaded_loc.items()}
                except Exception:
                    pass

        for ctrl in raw.get("controller", []):
            if "name" in ctrl:
                spec.controllers[ctrl["name"]] = ctrl

        for res in raw.get("resource", []):
            if "name" in res:
                spec.resources[res["name"]] = res

        agent_raw = raw.get("agent", [])
        if isinstance(agent_raw, dict):
            spec.agents = [agent_raw]
        elif isinstance(agent_raw, list):
            spec.agents = list(agent_raw)

        spec._merge_fragment(raw)

        for imp in raw.get("import", []):
            imp_path = root / imp
            if not imp_path.is_file():
                continue
            frag = load_jsonc(imp_path)
            if isinstance(frag, dict):
                spec._merge_fragment(frag)

        return spec

    def _merge_fragment(self, frag: dict[str, Any]) -> None:
        for task in frag.get("task", []):
            if isinstance(task, dict) and "name" in task:
                self.tasks[task["name"]] = task

        pretask = frag.get("pretask")
        if isinstance(pretask, dict) and "name" in pretask:
            self.pretasks[pretask["name"]] = pretask
        elif isinstance(pretask, list):
            for pt in pretask:
                if isinstance(pt, dict) and "name" in pt:
                    self.pretasks[pt["name"]] = pt

        opts = frag.get("option", {})
        if isinstance(opts, dict):
            self.options.update(opts)

        for gopt in frag.get("global_option", []):
            if gopt not in self.global_options:
                self.global_options.append(gopt)

    def _resolve_option_pipeline_override(
        self,
        opt_name: str,
        option_values: dict[str, Any],
        override_out: dict[str, Any],
        warnings: list[str],
        controller_name: str | None = None,
        visited: set[str] | None = None,
    ) -> None:
        if visited is None:
            visited = set()
        if opt_name in visited:
            return
        visited.add(opt_name)

        opt_def = self.options.get(opt_name)
        if not opt_def:
            warnings.append(f"Option '{opt_name}' not found in interface.json (skipped)")
            return

        # Skip controller-restricted options when running on a different controller
        allowed_ctrls = opt_def.get("controller")
        if controller_name and allowed_ctrls and controller_name not in allowed_ctrls:
            return

        opt_type = opt_def.get("type", "select")
        user_val = option_values.get(opt_name)

        if opt_type == "select":
            cases = opt_def.get("cases", [])
            case_name = None
            if isinstance(user_val, dict):
                case_name = user_val.get("caseName")
            elif isinstance(user_val, str):
                case_name = user_val
            if not case_name:
                case_name = opt_def.get("default_case") or (cases[0]["name"] if cases else None)

            matched = next((c for c in cases if c.get("name") == case_name), None)
            if matched is None and cases:
                fallback = opt_def.get("default_case") or cases[0]["name"]
                warnings.append(
                    f"Option '{opt_name}': case '{case_name}' not found, falling back to '{fallback}'"
                )
                matched = next((c for c in cases if c.get("name") == fallback), cases[0])
            if matched:
                if isinstance(matched.get("pipeline_override"), dict):
                    deep_merge(override_out, matched["pipeline_override"])
                for sub_opt in matched.get("option", []):
                    self._resolve_option_pipeline_override(
                        sub_opt, option_values, override_out, warnings, controller_name, visited
                    )

        elif opt_type == "switch":
            cases = opt_def.get("cases", [])
            case_name: str | None = None
            if isinstance(user_val, dict):
                if "value" in user_val and isinstance(user_val["value"], bool):
                    case_name = "Yes" if user_val["value"] else "No"
                elif "caseName" in user_val:
                    case_name = str(user_val["caseName"])
            elif isinstance(user_val, bool):
                case_name = "Yes" if user_val else "No"
            elif isinstance(user_val, str):
                low = user_val.strip().lower()
                if low in ("true", "yes", "1", "on"):
                    case_name = "Yes"
                elif low in ("false", "no", "0", "off"):
                    case_name = "No"
                else:
                    case_name = user_val

            if not case_name:
                case_name = opt_def.get("default_case", "No")

            matched = next(
                (c for c in cases if str(c.get("name", "")).lower() == case_name.lower()),
                None,
            )
            if matched is None and cases:
                # Some switches use non-Yes/No case names; map bool to first/second if needed
                if isinstance(user_val, dict) and isinstance(user_val.get("value"), bool) and len(cases) >= 2:
                    matched = cases[0] if user_val["value"] else cases[1]
                else:
                    fallback = opt_def.get("default_case") or cases[0]["name"]
                    warnings.append(
                        f"Switch option '{opt_name}': case '{case_name}' not found, falling back to '{fallback}'"
                    )
                    matched = next((c for c in cases if c.get("name") == fallback), cases[0])
            if matched:
                if isinstance(matched.get("pipeline_override"), dict):
                    deep_merge(override_out, matched["pipeline_override"])
                for sub_opt in matched.get("option", []):
                    self._resolve_option_pipeline_override(
                        sub_opt, option_values, override_out, warnings, controller_name, visited
                    )

        elif opt_type == "checkbox":
            cases = opt_def.get("cases", [])
            selected: list[str] | None = None
            if isinstance(user_val, dict) and isinstance(user_val.get("caseNames"), list):
                selected = [str(x) for x in user_val["caseNames"]]
            elif isinstance(user_val, list):
                selected = [str(x) for x in user_val]
            elif isinstance(user_val, str):
                selected = [s.strip() for s in user_val.split(",") if s.strip()]

            if selected is None:
                default_cases = opt_def.get("default_case", [])
                selected = list(default_cases) if isinstance(default_cases, list) else []

            case_map = {c.get("name"): c for c in cases if "name" in c}
            for cname in selected:
                matched = case_map.get(cname)
                if matched is None:
                    warnings.append(f"Checkbox option '{opt_name}': case '{cname}' not found (skipped)")
                    continue
                if isinstance(matched.get("pipeline_override"), dict):
                    deep_merge(override_out, matched["pipeline_override"])
                for sub_opt in matched.get("option", []):
                    self._resolve_option_pipeline_override(
                        sub_opt, option_values, override_out, warnings, controller_name, visited
                    )

        elif opt_type == "input":
            inputs = opt_def.get("inputs", [])
            values_map: dict[str, Any] = {}
            if isinstance(user_val, dict):
                if isinstance(user_val.get("values"), dict):
                    values_map = user_val["values"]
                else:
                    values_map = user_val
            elif user_val is not None and len(inputs) == 1:
                values_map = {inputs[0]["name"]: user_val}

            replacements: dict[str, Any] = {}
            for inp in inputs:
                iname = inp.get("name")
                if not iname:
                    continue
                raw_v = values_map.get(iname, inp.get("default", ""))
                if raw_v is None or raw_v == "":
                    raw_v = inp.get("default", "")
                try:
                    replacements[iname] = _coerce_pipeline_value(raw_v, inp.get("pipeline_type"))
                except (ValueError, TypeError):
                    warnings.append(
                        f"Input option '{opt_name}.{iname}': invalid value {raw_v!r}, using default {inp.get('default')!r}"
                    )
                    replacements[iname] = _coerce_pipeline_value(
                        inp.get("default", ""), inp.get("pipeline_type")
                    )

            po = opt_def.get("pipeline_override")
            if isinstance(po, dict):
                resolved = _substitute_placeholders(po, replacements)
                deep_merge(override_out, resolved)

        elif opt_type == "hotkey":
            hotkeys = opt_def.get("hotkeys", [])
            values_map = {}
            if isinstance(user_val, dict):
                if isinstance(user_val.get("values"), dict):
                    values_map = user_val["values"]
                else:
                    values_map = user_val

            replacements = {}
            for hk in hotkeys:
                hname = hk.get("name")
                if not hname:
                    continue
                key_str = values_map.get(hname) or hk.get("default")
                if not key_str:
                    continue
                try:
                    vk = key_name_to_vk(key_str)
                    replacements[f"{hname}.primary"] = vk
                    replacements[hname] = vk
                except ValueError as exc:
                    warnings.append(f"Hotkey option '{opt_name}.{hname}': {exc}")

            po = opt_def.get("pipeline_override")
            if isinstance(po, dict):
                resolved = _substitute_placeholders(po, replacements)
                deep_merge(override_out, resolved)

    def compile_task_override(
        self,
        task_name: str,
        task_option_values: dict[str, Any] | None = None,
        global_option_values: dict[str, Any] | None = None,
        controller_name: str | None = None,
    ) -> tuple[str, dict[str, Any], list[str]]:
        """Compile a task's entry name and full pipeline_override dict.

        Returns `(entry, pipeline_override, warnings)`.
        """
        task_def = self.tasks.get(task_name)
        if not task_def:
            raise KeyError(f"Task '{task_name}' not found in interface.json")

        entry = str(task_def["entry"])
        override: dict[str, Any] = {}
        warnings: list[str] = []

        # 1. Global options (Keymap, ZiplineRouting, etc.)
        g_vals = global_option_values or {}
        for gopt in self.global_options:
            self._resolve_option_pipeline_override(
                gopt, g_vals, override, warnings, controller_name=controller_name
            )

        # 2. Controller-level options (if any)
        if controller_name and controller_name in self.controllers:
            for copt in self.controllers[controller_name].get("option", []):
                self._resolve_option_pipeline_override(
                    copt, g_vals, override, warnings, controller_name=controller_name
                )

        # 3. Task base pipeline_override
        if isinstance(task_def.get("pipeline_override"), dict):
            deep_merge(override, task_def["pipeline_override"])

        # 4. Task-specific options (merged with global values as fallback)
        merged_vals = dict(g_vals)
        if task_option_values:
            merged_vals.update(task_option_values)

        for opt_name in task_def.get("option", []):
            self._resolve_option_pipeline_override(
                opt_name, merged_vals, override, warnings, controller_name=controller_name
            )

        return entry, override, warnings

    def compile_pretask_options(
        self,
        pretask_name: str,
        option_values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        """Compile pretask definition and flat options JSON dict for CLI passing.

        Returns `(pretask_def, options_json_dict, warnings)`.
        """
        pt_def = self.pretasks.get(pretask_name)
        if not pt_def:
            raise KeyError(f"Pretask '{pretask_name}' not found in interface.json")

        vals = option_values or {}
        flat_opts: dict[str, Any] = {}
        warnings: list[str] = []
        visited: set[str] = set()

        def _collect(opt_name: str) -> None:
            if opt_name in visited:
                return
            visited.add(opt_name)
            opt_def = self.options.get(opt_name)
            if not opt_def:
                warnings.append(f"Pretask option '{opt_name}' not found in interface.json")
                return
            opt_type = opt_def.get("type", "select")
            user_val = vals.get(opt_name)

            if opt_type == "select":
                cases = opt_def.get("cases", [])
                case_name = (
                    user_val.get("caseName")
                    if isinstance(user_val, dict)
                    else (user_val if isinstance(user_val, str) else None)
                )
                if not case_name:
                    case_name = opt_def.get("default_case") or (cases[0]["name"] if cases else "")
                flat_opts[opt_name] = case_name
                matched = next((c for c in cases if c.get("name") == case_name), None)
                if matched:
                    for sub in matched.get("option", []):
                        _collect(sub)

            elif opt_type == "switch":
                cases = opt_def.get("cases", [])
                if isinstance(user_val, dict) and isinstance(user_val.get("value"), bool):
                    case_name = "Yes" if user_val["value"] else "No"
                elif isinstance(user_val, bool):
                    case_name = "Yes" if user_val else "No"
                elif isinstance(user_val, str):
                    low = user_val.strip().lower()
                    case_name = "Yes" if low in ("true", "yes", "1", "on") else "No"
                else:
                    case_name = opt_def.get("default_case", "No")
                flat_opts[opt_name] = case_name
                matched = next(
                    (c for c in cases if str(c.get("name", "")).lower() == case_name.lower()),
                    None,
                )
                if matched:
                    for sub in matched.get("option", []):
                        _collect(sub)

            elif opt_type == "checkbox":
                cases = opt_def.get("cases", [])
                if isinstance(user_val, dict) and isinstance(user_val.get("caseNames"), list):
                    selected = [str(x) for x in user_val["caseNames"]]
                elif isinstance(user_val, list):
                    selected = [str(x) for x in user_val]
                else:
                    default_c = opt_def.get("default_case", [])
                    selected = list(default_c) if isinstance(default_c, list) else []
                flat_opts[opt_name] = selected
                case_map = {c.get("name"): c for c in cases if "name" in c}
                for cname in selected:
                    matched = case_map.get(cname)
                    if matched:
                        for sub in matched.get("option", []):
                            _collect(sub)

            elif opt_type == "input":
                inputs = opt_def.get("inputs", [])
                values_map = (
                    user_val.get("values", user_val) if isinstance(user_val, dict) else {}
                )
                sub_dict: dict[str, Any] = {}
                for inp in inputs:
                    iname = inp.get("name")
                    if not iname:
                        continue
                    sub_dict[iname] = values_map.get(iname, inp.get("default", ""))
                flat_opts[opt_name] = sub_dict

        for opt_name in pt_def.get("option", []):
            _collect(opt_name)

        return pt_def, flat_opts, warnings
