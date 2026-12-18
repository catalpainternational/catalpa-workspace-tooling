"""A deploy or rollback cut off at any step, then recovered with `rollback`.

The server below keeps a model of the site's database that behaves as Partisipa's snapshot-db
does (freeze sets the database aside and copies it, thaw puts it back, take-frozen dumps and
drops what is set aside, restore loads a dump), and each colour migrates the database to its
own version when it starts. The connection is cut before or after every command dk sends, in
turn. After each cut, the operator clears the stale lock and runs `rollback`. Two things must
never happen:

- a colour starts on a database a newer version has already migrated (old code, new schema);
- the database as it was before the deploy is gone from everywhere (live, set aside, dumps).

And a rollback that reports success leaves the live colour on a database of its own version.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

import pytest

from catalpa_tooling.fcos import bluegreen as bg
from tests.test_fcos_bluegreen import FakeServer, _render


@dataclass(frozen=True)
class Db:
    schema: int
    rows: frozenset[str]


class Cut(ConnectionError):
    pass


class SimServer(FakeServer):
    def __init__(self, files):
        super().__init__(files)
        #: The version each colour holds: a deploy installs a newer one into the idle colour.
        self.version = {"blue": 1, "green": 0}
        self.db: dict[str, Db | None] = {"app": Db(1, frozenset({"before-deploy"})), "before": None}
        self.dumps: dict[str, Db] = {}
        self.violations: list[str] = []
        self.sent = 0
        self.cut_at: tuple[int, str] | None = None  # (n-th command, "before" or "after")
        #: A hook that fails every time: (verb, "clean") fails having done nothing, (verb,
        #: "after") fails having done its work (and printed what it would have).
        self.failing: tuple[str, str] | None = None
        self.written = {"before-deploy"}

    def ssh(self, login, command, *, input=None, check=True):
        self.sent += 1
        if self.cut_at == (self.sent, "before"):
            raise Cut(command)
        r = self._run(login, command, input=input, check=check)
        if self.cut_at == (self.sent, "after"):
            raise Cut(command)
        return r

    def _run(self, login, command, *, input, check):
        role = next(r for r, m in self.manifests.items() if m["user"] == login)
        if command.startswith("cd /etc/dk/") and "snapshot-db" in command:
            words = command.split("bin/", 1)[1].split()
            verb, args = words[2], words[3:]
            self.calls.append((role, f"hook {verb}"))
            if self.failing == (verb, "clean"):
                return subprocess.CompletedProcess([], 1, b"", b"")
            rc, out = self._snapshot_db(verb, args)
            if self.failing == (verb, "after"):
                rc = 1
            return subprocess.CompletedProcess([], rc, out.encode(), b"")
        if "systemctl --user start" in command and role in bg.COLOURS:
            app = self.db["app"]
            if app is not None:
                if app.schema > self.version[role]:
                    self.violations.append(f"{role} (v{self.version[role]}) started on schema v{app.schema}")
                else:
                    self.db["app"] = Db(self.version[role], app.rows)
        return super().ssh(login, command, input=input, check=check)

    def _snapshot_db(self, verb, args):
        app, before = self.db["app"], self.db["before"]
        if verb == "frozen":
            return (0 if before else 1), ""
        if verb == "freeze":
            if before:
                return 2, ""
            self.db["before"] = app
            return 0, ""
        if verb == "thaw":
            if before:
                self.db.update(app=before, before=None)
            return 0, ""  # Partisipa's thaw with nothing set aside succeeds
        if verb == "take-frozen":
            if not before:
                return 0, ""
            path = f"/snapshots/{len(self.dumps)}.dump"
            self.dumps[path] = before
            self.db["before"] = None
            return 0, path + "\n"
        if verb == "keep":
            if not app:
                return 0, ""
            path = f"/snapshots/kept/{len(self.dumps)}.dump"
            self.dumps[path] = app
            return 0, path + "\n"
        if verb == "restore":
            if args[0] not in self.dumps:
                return 2, ""
            self.db["app"] = self.dumps[args[0]]
            return 0, ""
        raise AssertionError(verb)

    def install(self, role: str) -> bool:
        if role in bg.COLOURS:
            self.version[role] = max(self.version.values()) + 1
        return False

    def traffic(self) -> None:
        """Visitors write to the live database."""
        app = self.db["app"]
        if app is not None and self.state.get("live"):
            row = f"row-{len(self.written)}"
            self.written.add(row)
            self.db["app"] = Db(app.schema, app.rows | {row})

    def every_row_survives(self) -> bool:
        held = [self.db["app"], self.db["before"], *self.dumps.values()]
        return self.written <= set().union(*(d.rows for d in held if d is not None))

    def pre_deploy_database_survives(self) -> bool:
        held = [self.db["app"], self.db["before"], *self.dumps.values()]
        return any(d is not None and d.schema == 1 and "before-deploy" in d.rows for d in held)


def _site(tmp_path, monkeypatch):
    server = SimServer(_render(tmp_path))
    monkeypatch.setattr(bg, "install", lambda site, role: server.install(role))
    monkeypatch.setattr(bg, "pull", lambda site, role: None)
    s = bg.Site(
        env_name="staging",
        manifests=server.manifests,
        committed={},
        target=server,
        say=lambda m: None,
        sleep=lambda s: None,
    )
    server.state["live"] = "blue"
    return s, server


def _commands(tmp_path, monkeypatch, *, after_a_deploy: bool) -> int:
    where = tmp_path / f"count-{after_a_deploy}"
    where.mkdir()
    s, server = _site(where, monkeypatch)
    if after_a_deploy:
        assert bg.deploy(s) == 0
        server.sent = 0
        assert bg.rollback(s) == 0
    else:
        assert bg.deploy(s) == 0
    assert not server.violations
    return server.sent


def _recover(s, server):
    """What the operator does after a cut: clear the stale lock, then roll back."""
    server.cut_at = None
    server.locked = False
    rc = bg.rollback(s)
    assert not server.violations, server.violations
    assert server.pre_deploy_database_survives(), server.db
    assert "mark" not in server.state, ("still refusing every command", rc, server.state)
    if rc == 0:
        live = server.state["live"]
        assert server.db["app"].schema == server.version[live], (live, server.db)
    return rc


#: The commands a deploy (from blue) and the rollback after it send. If dk sends more or fewer,
#: test_every_command_is_cut fails: change these so every command is cut.
DEPLOY_COMMANDS = 32
ROLLBACK_COMMANDS = 26


def test_every_command_is_cut(tmp_path, monkeypatch):
    assert _commands(tmp_path, monkeypatch, after_a_deploy=False) == DEPLOY_COMMANDS
    assert _commands(tmp_path, monkeypatch, after_a_deploy=True) == ROLLBACK_COMMANDS


def _cuts(commands: int) -> list[tuple[int, str]]:
    return [(n, when) for n in range(1, commands + 1) for when in ("before", "after")]


@pytest.mark.parametrize(("n", "when"), _cuts(DEPLOY_COMMANDS))
def test_a_deploy_cut_off_at_any_step_then_rolled_back(tmp_path, monkeypatch, n, when):
    s, server = _site(tmp_path, monkeypatch)
    server.cut_at = (n, when)
    with pytest.raises(Cut):
        bg.deploy(s)
    assert not server.violations, server.violations
    _recover(s, server)


@pytest.mark.parametrize(("n", "when"), _cuts(ROLLBACK_COMMANDS))
def test_a_rollback_cut_off_at_any_step_then_run_again(tmp_path, monkeypatch, n, when):
    s, server = _site(tmp_path, monkeypatch)
    assert bg.deploy(s) == 0
    server.sent = 0
    server.cut_at = (n, when)
    with pytest.raises(Cut):
        bg.rollback(s)
    assert not server.violations, server.violations
    _recover(s, server)


def test_the_model_sees_old_code_on_a_new_database(tmp_path, monkeypatch):
    """The check the tests above rely on: blue (v1) starting after green (v2) migrated."""
    s, server = _site(tmp_path, monkeypatch)
    server.db["app"] = Db(2, frozenset({"before-deploy"}))
    s.start("blue")
    assert server.violations == ["blue (v1) started on schema v2"]


HOOK_FAILURES = [
    (verb, how)
    for verb in ("frozen", "freeze", "thaw", "take-frozen", "keep", "restore")
    for how in ("clean", "after")
]


@pytest.mark.parametrize(("verb", "how"), HOOK_FAILURES)
def test_a_hook_that_keeps_failing_never_loses_a_row_or_runs_old_code_on_a_new_database(
    tmp_path, monkeypatch, verb, how
):
    """Deploys and rollbacks while one hook fails every time, then again once it is fixed.
    Visitors write between every step; no row may be lost from the live database, what is
    set aside and the dumps together, and no colour may start on a newer version's schema."""
    s, server = _site(tmp_path, monkeypatch)
    server.failing = (verb, how)
    for step in (bg.deploy, bg.deploy, bg.rollback, bg.deploy, None, bg.rollback, bg.deploy, bg.rollback):
        if step is None:
            server.failing = None
            continue
        rc = step(s)
        assert not server.violations, (step.__name__, server.violations)
        assert server.every_row_survives(), (step.__name__, server.db, server.dumps)
        if rc == 0 and server.db["app"] is not None:
            live = server.state["live"]
            assert server.db["app"].schema == server.version[live], (step.__name__, live, server.db)
        server.traffic()
