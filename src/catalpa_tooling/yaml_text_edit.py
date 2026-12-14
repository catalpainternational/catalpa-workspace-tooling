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


def _multi_document(text: str) -> bool:
    markers = [ln for ln in text.splitlines() if re.match(r"^(---|\.\.\.)(\s|$)", ln)]
    # one leading `---` is just a start marker
    return len(markers) > (1 if markers and markers[0].startswith("---") and text.lstrip().startswith("---") else 0)


def set_top_level_scalar(text: str, key: str, value: object) -> str:
    """``text`` with top-level ``key`` set to the scalar ``value``.

    An existing ``key:`` line is replaced in place (its trailing comment stays); a missing key is
    appended after the last line. Raises ``UnsupportedEdit``, saying why, rather than guess when
    the file is not a single plain mapping document (BOM, several documents, invalid YAML), the
    key is duplicated, its value spans several lines, or the edit would not read back as
    ``value``.
    """
    if text.startswith("\ufeff"):
        raise UnsupportedEdit("the file starts with a byte order mark")
    if _multi_document(text):
        raise UnsupportedEdit("the file has several YAML documents (or a `...` end marker)")
    try:
        before = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise UnsupportedEdit(f"the file is not valid YAML ({exc.__class__.__name__})") from exc
    if before is not None and not isinstance(before, dict):
        raise UnsupportedEdit("the file is not a mapping")

    new_line = _scalar_line(key, value)
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    pattern = re.compile(rf"^{re.escape(key)}:(?P<rest>[ \t]*.*)$")
    hits = [i for i, ln in enumerate(lines) if pattern.match(ln.rstrip("\r\n"))]
    if len(hits) > 1:
        raise UnsupportedEdit(f"{key} appears {len(hits)} times at the top level")
    if hits:
        i = hits[0]
        line = lines[i]
        rest = pattern.match(line.rstrip("\r\n")).group("rest").strip()
        if rest.startswith(("|", ">")):
            raise UnsupportedEdit(f"{key} is a block scalar")
        for nxt in lines[i + 1 :]:
            if not nxt.strip() or nxt.lstrip().startswith("#"):
                continue
            if nxt[:1] in {" ", "\t"} or (not rest and nxt.startswith("- ")):
                raise UnsupportedEdit(f"{key}'s value spans several lines (or is a mapping or list)")
            break
        eol = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
        comment = _trailing_comment(rest) if rest and not rest.startswith("#") else (f"  {rest}" if rest else "")
        lines[i] = f"{new_line}{comment}{eol}"
        new = "".join(lines)
    else:
        sep = "" if not text or text.endswith("\n") else nl
        new = f"{text}{sep}{new_line}{nl}"
    try:
        after = yaml.safe_load(new)
    except yaml.YAMLError as exc:
        raise UnsupportedEdit("the edit would not leave valid YAML") from exc
    if not isinstance(after, dict) or after.get(key) != value:
        raise UnsupportedEdit(f"the edit would not set {key} (the line is not a plain one-line value)")
    return new
