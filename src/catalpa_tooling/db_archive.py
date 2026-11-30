"""Restore a ``pg_dump -Fc`` archive into an env's database, on any runtime (M5).

What ``db restore --file/--dumps`` and ``dk transfer`` share. Written once over
``stack_backend.StackBackend``: the compose and quadlet envs differ only in how a file gets into
the db container, how a script runs there, and how the hooks run, which are backend methods.

1. refuse anything that isn't a ``pg_dump -Fc`` archive (the magic bytes), before touching anything;
2. make sure db is running and copy the archive into the db container;
3. read all of it there with ``pg_restore -f /dev/null``, which catches a truncated or corrupt
   archive that has a valid header (``--list`` reads only the table of contents and misses a
   cut near the end); refuse, with nothing dropped, if that fails;
3b. optionally stop the stack's writers (db stays);
4. replace the database with an empty one, then ``pg_restore`` the archive;
5. remove the copy, start the writers again, then run the post-restore hooks.
"""

from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from catalpa_tooling.stack_backend import StackBackend

_LABEL = {"app": "app", "metabase": "Metabase"}


def stage_archive(b: StackBackend, archive: Path) -> tuple[int, str | None]:
    """Copy ``archive`` into the db container and read all of it with ``pg_restore -f /dev/null``
    there (output discarded), before anything is dropped. Returns ``(rc, path in db)``: on a
    non-zero ``rc`` the copy is already removed and the path is ``None``. The caller removes the
    copy otherwise (``unstage_archive``)."""
    prefix = b.config.ops.pgbackrest.restore_temp_prefix
    remote = f"/tmp/{prefix}{os.urandom(8).hex()}.dump"
    rc = b.ensure_db_running()
    if rc != 0:
        return rc, None
    print(f"db restore: copying {archive} ({archive.stat().st_size} bytes) into db …", file=sys.stderr)
    rc = b.copy_into_db(archive, remote)  # even a failed copy may leave a file: the cleanup is `rm -f`
    if rc != 0:
        print("db restore: copying the archive failed; nothing was touched", file=sys.stderr)
        unstage_archive(b, remote)
        return rc or 1, None
    rc = b.db_sh(f"pg_restore -f /dev/null {shlex.quote(remote)}")
    if rc != 0:
        print(
            f"db restore: refusing: pg_restore can't read all of {archive} (truncated or corrupt?). "
            f"Nothing was dropped: {b.env_name}'s databases are as they were.",
            file=sys.stderr,
        )
        unstage_archive(b, remote)
        return rc or 1, None
    return 0, remote


def unstage_archive(b: StackBackend, remote: str) -> None:
    b.db_sh(f"rm -f {shlex.quote(remote)}", root=True)


def restore_archive(
    b: StackBackend,
    archive: Path,
    extra_pg_restore_args: Sequence[str] = (),
    *,
    target: Literal["app", "metabase"] = "app",
    stop_app: bool = False,
    run_hooks: bool = True,
    staged: str | None = None,
    dropped: list[str] | None = None,
) -> int:
    """Replace ``b``'s ``target`` database with ``archive``.

    ``stop_app`` stops the stack's writers around the restore (quadlet's ``db restore`` does;
    compose's never has). ``run_hooks`` runs the post-restore hooks once they are back.
    ``staged`` is the path of a copy ``stage_archive`` already made and checked in db (the caller
    removes it); without it the archive is copied and checked here. ``dropped`` collects
    ``target`` once the database has been replaced with an empty one.
    """
    from catalpa_tooling.pgbackrest_db import (
        _pg_restore_compose_inner_script,
        _pg_restore_promote_app_superuser,
        compose_pg_restore_extras_for_config,
        drop_create_app_database_script,
        pg_dump_archive_error,
    )

    config = b.config
    label = _LABEL[target]
    err = pg_dump_archive_error(archive)
    if err:
        print(f"db restore: {err}", file=sys.stderr)
        return 1
    stopped: object = None
    stop_tried = False
    remote = staged
    own_copy = staged is None
    try:
        if own_copy:
            rc, remote = stage_archive(b, archive)
            if rc != 0:
                return rc
        assert remote is not None
        stop_tried = stop_app
        stopped = b.stop_writers() if stop_app else None  # db stays up

        print(f"db restore: replacing {label} database with an empty database before restore …", file=sys.stderr)
        postgis = config.native.reset_db.postgis if target == "app" else False
        rc = b.db_sh(drop_create_app_database_script(postgis=postgis, target=target))
        if rc != 0:
            return rc
        if dropped is not None:
            dropped.append(target)  # only once it is really empty: the failure message says so

        extras = compose_pg_restore_extras_for_config(config, list(extra_pg_restore_args))
        restore_as_super = config.native.reset_db.restore_as_super
        inner = _pg_restore_compose_inner_script(
            target,
            extras,
            container_path=remote,
            promote_app_superuser=_pg_restore_promote_app_superuser(
                extras, target=target, restore_as_super=restore_as_super
            ),
            postgis=config.native.reset_db.postgis,
            restore_as_super=restore_as_super,
        )
        print("db restore: pg_restore …", file=sys.stderr)
        rc = b.db_sh(inner)
        if rc != 0:
            print(
                f"db restore: pg_restore failed. The {label} database in {b.env_name} is now EMPTY (it was "
                f"dropped and recreated before the restore). Restore it again from a good dump, or run the "
                f"pgBackRest restore (`dk {b.env_name} db restore` with no --file) if this env has backups."
                + (f" {b.env_name}'s app stays stopped until then." if stop_app else ""),
                file=sys.stderr,
            )
            return rc
    finally:
        if own_copy and remote is not None:
            unstage_archive(b, remote)
        if stop_tried:
            b.start_writers(stopped)
    if not run_hooks:
        # The caller runs the hooks and reports when the whole job is done (``dk transfer``).
        return 0
    rc = b.run_post_restore_hooks(target)
    if rc == 0:
        print("db restore: done.", file=sys.stderr)
    return rc

