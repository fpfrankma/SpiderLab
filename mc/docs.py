"""Markdown documents with a small header: the one file format every agent reads and writes.

    ---
    id: MATH-003
    title: Isolate the large-prime tail bottleneck
    depends_on: [MATH-001, MATH-002]
    needs_approval: true
    ---
    Free markdown body.

The header is a strict subset of YAML: `key: value` lines, `[a, b]` or `- item` lists, integers,
true/false, and an empty value for "none". No YAML library is needed, and anything an agent can
type by hand parses.
"""
from __future__ import annotations

import json
import re

FENCE = "---"
_INT = re.compile(r"^-?\d+$")
_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:(.*)$")


class FormatError(ValueError):
    pass


def _scalar(raw: str):
    v = raw.strip()
    if v == "" or v in ("~", "null", "None"):
        return None
    if v.startswith('"') and v.endswith('"') and len(v) >= 2:
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v[1:-1]
    if v.startswith("'") and v.endswith("'") and len(v) >= 2:
        return v[1:-1]
    if v.lower() in ("true", "yes"):
        return True
    if v.lower() in ("false", "no"):
        return False
    if _INT.match(v):
        return int(v)
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [] if not inner else [_scalar(p) for p in _split_list(inner)]
    return v


def parse(text: str) -> tuple[dict, str]:
    """Header and body of a document. A document without a header is all body."""
    text = text.replace("\r\n", "\n").lstrip("\ufeff")
    lines = text.split("\n")
    if not lines or lines[0].strip() != FENCE:
        return {}, text
    meta: dict = {}
    key = None
    for i in range(1, len(lines)):
        line = lines[i]
        if line.strip() == FENCE:
            body = "\n".join(lines[i + 1:])
            return meta, body.lstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s*(.*)$", line) or re.match(r"^-\s+(.*)$", line)
        if item and key is not None:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(_scalar(item.group(1)))
            continue
        m = _KEY.match(line)
        if not m:
            raise FormatError(f"header line {i + 1} is not `key: value`: {line!r}")
        key = m.group(1)
        meta[key] = _scalar(m.group(2))
    raise FormatError("header opened with --- but never closed")


def _split_list(inner: str) -> list[str]:
    parts, cur, quoted = [], "", False
    for ch in inner:
        if ch == '"':
            quoted = not quoted
        if ch == "," and not quoted:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def _fmt(v, in_list: bool = False) -> str:
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_fmt(x, True) for x in v) + "]"
    s = str(v).replace("\n", " ").strip()
    needs_quotes = _scalar(s) != s or s.startswith(("[", '"', "'", "#")) or (in_list and ("," in s or "]" in s))
    return json.dumps(s, ensure_ascii=False) if needs_quotes else s


def dump(meta: dict, body: str = "", order: list[str] | None = None) -> str:
    keys = list(order or [])
    keys += [k for k in meta if k not in keys]
    out = [FENCE]
    for k in keys:
        if k in meta:
            out.append(f"{k}: {_fmt(meta[k])}".rstrip())
    out.append(FENCE)
    body = body.strip("\n")
    return "\n".join(out) + "\n" + (body + "\n" if body else "")


# A manual agent (a ChatGPT chat) answers with one paste that may hold several documents:
#
#   === report ===
#   ---
#   outcome: done
#   ---
#   ...
#   === message ===
#   ---
#   to: claude
#   ---
#
# Text without any separator is a report.
_SEP = re.compile(r"^===\s*(report|message|task|decision)\s*===\s*$", re.I | re.M)


def split_reply(text: str) -> list[tuple[str, dict, str]]:
    text = text.replace("\r\n", "\n")
    marks = list(_SEP.finditer(text))
    if not marks:
        meta, body = parse(text.strip("\n") + "\n")
        return [("report", meta, body)]
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        chunk = text[m.end():end].strip("\n")
        meta, body = parse(chunk + "\n")
        out.append((m.group(1).lower(), meta, body))
    return out
