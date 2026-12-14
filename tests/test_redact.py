"""#333: one redaction helper for every printer of file contents or argv."""

from __future__ import annotations

import pytest

from catalpa_tooling import run_cmd as rc
from catalpa_tooling.redact import (
    REDACTED,
    format_command_for_display,
    is_secret_key,
    redact_argv,
    redact_env_text,
)


@pytest.mark.parametrize(
    "key",
    ["ZBX_TLSPSK", "RESTIC_PASSWORD", "AWS_SECRET_ACCESS_KEY", "GH_TOKEN", "export ZBX_TLSPSK", "--password", "PRIVATE_KEY"],
)
def test_secret_keys(key: str) -> None:
    assert is_secret_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "ZBX_TLSPSKIDENTITY",
        "RESTIC_PASSWORD_FILE",
        "ZBX_TLSPSKFILE",
        "AWS_SHARED_CREDENTIALS_FILE",
        "--no-password",
        "--password-stdin",
        "COMPOSE_PROJECT_NAME",
    ],
)
def test_not_secret_keys(key: str) -> None:
    assert not is_secret_key(key)


def test_redact_env_text_keeps_other_lines_exactly() -> None:
    raw = "# note\n  A=1\nZBX_TLSPSK=abc=def\nexport DB_PASSWORD=x\n\nplain line\n"
    out = redact_env_text(raw)
    assert out == f"# note\n  A=1\nZBX_TLSPSK={REDACTED}\nexport DB_PASSWORD={REDACTED}\n\nplain line\n"


def test_redact_argv_hides_env_and_flag_values() -> None:
    argv = [
        "docker", "run", "-e", "DJANGO_SECRET_KEY=s3cret", "-e", "AWS_SECRET_ACCESS_KEY", "-e", "DEBUG=1",
        "-e", "RESTIC_PASSWORD_FILE=/run/secrets/p", "--secret", "db_password", "--password=hunter2",
        "--token", "tok", "--no-password", "dbname", "img",
    ]  # fmt: skip
    out = redact_argv(argv)
    assert "s3cret" not in out and "hunter2" not in " ".join(out) and "tok" not in out
    assert "DJANGO_SECRET_KEY=" + REDACTED in out
    assert "--password=" + REDACTED in out
    assert out[out.index("--token") + 1] == REDACTED
    # Not secrets: names without a value, file paths, secret references, unrelated flags.
    assert "AWS_SECRET_ACCESS_KEY" in out and "DEBUG=1" in out
    assert "RESTIC_PASSWORD_FILE=/run/secrets/p" in out
    assert out[out.index("--secret") + 1] == "db_password"
    assert out[out.index("--no-password") + 1] == "dbname"


def test_format_command_for_display_quotes_and_redacts() -> None:
    assert format_command_for_display(["echo", "a b", "TOKEN=x"]) == f"echo 'a b' 'TOKEN={REDACTED}'"


def test_run_echoes_redacted_command_but_runs_the_real_one(capsys: pytest.CaptureFixture[str]) -> None:
    r = rc.run(["sh", "-c", 'printf %s "$0"', "API_TOKEN=abc123"], capture_output=True, text=True)
    err = capsys.readouterr().err
    assert "abc123" not in err and f"API_TOKEN={REDACTED}" in err
    assert r.stdout == "API_TOKEN=abc123"


def test_redact_argv_keeps_the_script_given_to_sh_c() -> None:
    """The real db fragment starts ``PGPASSWORD=;``; it is a script, so the echo must still show it."""
    from catalpa_tooling.db_password import PGPASSWORD_EXPORT

    script = PGPASSWORD_EXPORT + "pg_dump -Fc app"
    for shell_flag in ("-c", "-lc", "-ec"):
        argv = ["docker", "exec", "db", "sh", shell_flag, script]
        assert redact_argv(argv) == argv
    # An assignment that is not behind -c is still hidden.
    assert redact_argv(["env", "PGPASSWORD=hunter2", "psql"]) == ["env", f"PGPASSWORD={REDACTED}", "psql"]
