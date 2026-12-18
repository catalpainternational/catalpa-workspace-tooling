"""The AWS shared-credentials file restic's S3 backend reads (#149, M8).

Pure functions, shared by the quadlet render (``fcos``) and the compose render
(``compose_render``) so both build the same file and refuse the same values. Nothing here reads
a credential from disk or prints one."""

from __future__ import annotations

from collections.abc import Callable

#: The ``format`` of a composed secret whose value is this file (the manifests name it).
AWS_CREDENTIALS_FORMAT = "aws-credentials"


def aws_credentials_file(values: dict[str, str]) -> str:
    """The AWS shared-credentials file for ``values`` (``aws_access_key_id`` …), the ``default``
    profile that restic's S3 backend reads. A value with a line break is refused: it would add
    a line to the file."""
    for k, v in values.items():
        if any(c in v for c in "\r\n"):
            raise ValueError(f"{k}: a line break in the value")
        if v != v.strip() or (len(v) > 1 and v[0] == v[-1] and v[0] in "\"'"):
            raise ValueError(
                f"{k}: the value has leading or trailing whitespace, or is wrapped in quotes; an "
                "INI parser would change it"
            )
    return "[default]\n" + "".join(f"{k} = {values[k]}\n" for k in sorted(values))


def compose_aws_credentials(
    name: str, sources: dict[str, str], by_key: dict, hint: Callable[[str], str] | None = None
) -> tuple[str, str]:
    """(file text, problem) for the credentials file named ``name``: the ONE composer both the
    quadlet (``fcos.host.compose_secret``) and the compose render (``secret_file_text``) use, so
    they cannot drift.

    ``sources`` maps each field to its credential key (``{"aws_access_key_id":
    "restic_write_s3_access_key_id", …}``); ``by_key`` is the decrypted credentials, upper-case keys.
    Surrounding whitespace (a trailing newline from a pasted key) is stripped, as the old env-file
    path and dk's one-offs did; a line break INSIDE a value, a missing key and an empty one are
    problems. ``hint(key)`` adds a "(`files init` makes it)" style suffix to a missing key. Names
    only in a problem, never a value."""
    fields, problems = {}, []
    for field, key in sorted(sources.items()):
        value = by_key.get(key.upper())
        if value is None or isinstance(value, dict | list):
            problems.append(f"credentials.yaml has no {key.lower()}{hint(key) if hint else ''}")
        elif str(value).strip() == "":
            problems.append(f"{key.lower()} is present but empty in credentials.yaml")
        else:
            fields[field] = str(value).strip()
    if problems:
        return "", f"{name} (built from {', '.join(k.lower() for k in sources.values())}): " + "; ".join(problems)
    try:
        return aws_credentials_file(fields), ""
    except ValueError as exc:
        return "", f"{name}: {exc}"
