"""Set one top-level scalar key in a hand-written YAML file without touching anything else.

``info.yaml`` is committed and written by people: comments, quoting and indentation matter in
review. ``yaml.safe_dump`` of the whole file loses all three (#323), and PyYAML has no round-trip
mode; ``ruamel.yaml`` would, but is a new dependency for one edit. So the key's own line is
replaced (keeping a trailing comment), or the key is appended; every other byte stays.
"""

from __future__ import annotations

import re

import yaml


class UnsupportedEdit(ValueError):
    """The key exists but not as a one-line scalar (a mapping, list or block scalar)."""


def _scalar_line(key: str, value: object) -> str:
    """``key: value`` as PyYAML would write it, on one line (quoted when it needs to be)."""
    dumped = yaml.safe_dump({key: value}, default_flow_style=False, width=10**6, allow_unicode=True)
    return dumped.split("\n...", 1)[0].strip()


def _trailing_comment(rest: str) -> str:
    """The `` # comment`` after a value on a key's line, or ``""``."""
    rest = rest.rstrip("\n")
    if rest[:1] in {"'", '"'}:
        quote = rest[0]
        i = 1
        while i < len(rest):
            if rest[i] == "\\" and quote == '"':
                i += 2
                continue
            if rest[i] == quote:
                if quote == "'" and rest[i + 1 : i + 2] == "'":
                    i += 2
                    continue
                break
            i += 1
        rest = rest[i + 1 :]
        m = re.match(r"[ \t]*(#.*)$", rest)
        return f"  {m.group(1)}" if m else ""
    m = re.search(r"[ \t]+(#.*)$", rest)
    return f"  {m.group(1)}" if m else ""


def set_top_level_scalar(text: str, key: str, value: object) -> str:
    """``text`` with top-level ``key`` set to the scalar ``value``.

    An existing ``key:`` line is replaced in place (its trailing comment stays); a missing key is
    appended after the last line. Raises ``UnsupportedEdit`` when the existing value is not a
    one-line scalar, so a caller can say so instead of mangling it.
    """
    new_line = _scalar_line(key, value)
    lines = text.splitlines(keepends=True)
    pattern = re.compile(rf"^{re.escape(key)}:(?P<rest>[ \t]*.*)$")
    for i, line in enumerate(lines):
        m = pattern.match(line.rstrip("\r\n"))
        if not m:
            continue
        rest = m.group("rest").strip()
        if rest.startswith(("|", ">")) or rest.startswith(("[", "{")) and not rest.rstrip().endswith(("]", "}")):
            raise UnsupportedEdit(f"{key} is a block value")
        if not rest or rest.startswith("#"):
            # Empty: a scalar (null), unless an indented block or a list follows.
            for nxt in lines[i + 1 :]:
                if not nxt.strip() or nxt.lstrip().startswith("#"):
                    continue
                if nxt[:1] in {" ", "\t"} or nxt.startswith("- "):
                    raise UnsupportedEdit(f"{key} is a mapping or list")
                break
        eol = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
        comment = _trailing_comment(rest) if rest and not rest.startswith("#") else (f"  {rest}" if rest else "")
        lines[i] = f"{new_line}{comment}{eol}"
        return "".join(lines)
    sep = "" if not text or text.endswith("\n") else "\n"
    return f"{text}{sep}{new_line}\n"
