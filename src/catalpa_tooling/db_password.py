"""The shell fragment dk's own ``db`` commands use to get the Postgres superuser password.

Since M8 slice 7 (#149) the ``db`` container can have the password only as a file,
``/run/secrets/postgres_password`` (a compose secret sourced from ``POSTGRES_PASSWORD``, a Podman
``type=mount`` secret on quadlet hosts) with ``POSTGRES_PASSWORD_FILE`` on the stock image, and no
``POSTGRES_PASSWORD`` variable at all. Projects not migrated yet, ``dk dev`` and plain compose
still pass the variable. dk's shell snippets (``pg_dump``, ``pg_restore``, drop/create, post-restore
``db_psql``, quadlet ``db_psql`` hooks) must work with either, so they all start with
:data:`PGPASSWORD_EXPORT` instead of ``export PGPASSWORD="$POSTGRES_PASSWORD"``.

Rules (tested in ``tests/test_db_password.py``, which runs the fragment in a real ``sh``):

* The file wins when it exists, is readable and is not empty; that is what the server was
  initialised with (the stock image refuses both being set, so there is never a real conflict).
* At most one trailing newline is stripped from the file (the secret may legitimately end in
  whitespace; ``secrets push`` writes the value without one).
* Otherwise ``$POSTGRES_PASSWORD`` is used.
* If both are empty the snippet exits 1 with a message, unless the container runs
  ``POSTGRES_HOST_AUTH_METHOD=trust`` (a dev database with no password, where an empty
  ``PGPASSWORD`` is correct).
* The value lives in that one ``sh``'s variable and, exported, in the environment of the
  ``psql``/``pg_dump``/``pg_restore`` it starts: short-lived, never on a command line, never
  printed, never in the long-lived container environment.
"""

from __future__ import annotations

PG_PASSWORD_FILE = "/run/secrets/postgres_password"

#: POSIX sh, one line, safe under ``set -eu``. Ends with ``; `` so a command can follow.
PGPASSWORD_EXPORT = (
    f"PGPASSWORD=; if [ -r {PG_PASSWORD_FILE} ]; then "
    f"PGPASSWORD=$(cat {PG_PASSWORD_FILE}; echo x); PGPASSWORD=${{PGPASSWORD%x}}; "
    "_nl=$(printf '\\nx'); PGPASSWORD=${PGPASSWORD%\"${_nl%x}\"}; fi; "
    'if [ -z "$PGPASSWORD" ]; then PGPASSWORD=${POSTGRES_PASSWORD-}; fi; '
    'if [ -z "$PGPASSWORD" ] && [ "${POSTGRES_HOST_AUTH_METHOD-}" != trust ]; then '
    f'echo "dk: no database password: {PG_PASSWORD_FILE} is missing or empty and '
    'POSTGRES_PASSWORD is empty" >&2; exit 1; fi; '
    "export PGPASSWORD; "
)
