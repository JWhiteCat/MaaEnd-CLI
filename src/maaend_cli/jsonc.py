"""Lightweight JSONC parser (supports //, /* */ comments and trailing commas)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")


def strip_jsonc(text: str) -> str:
    """Strip JSONC comments and trailing commas while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escaped = False

    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
        else:
            if ch == '"':
                in_str = True
                out.append(ch)
                i += 1
            elif ch == "/" and i + 1 < n and text[i + 1] == "/":
                i += 2
                while i < n and text[i] != "\n":
                    i += 1
            elif ch == "/" and i + 1 < n and text[i + 1] == "*":
                i += 2
                while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                    i += 1
                i += 2
            else:
                out.append(ch)
                i += 1

    return _TRAILING_COMMA_RE.sub(r"\1", "".join(out))


def loads_jsonc(text: str) -> Any:
    return json.loads(strip_jsonc(text))


def load_jsonc(path: Path) -> Any:
    return loads_jsonc(path.read_text(encoding="utf-8-sig"))
