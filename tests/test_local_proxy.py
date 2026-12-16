"""Tests for catalpa_tooling.local_proxy."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from catalpa_tooling import local_proxy
from catalpa_tooling.config import ProjectConfig
from catalpa_tooling.local_proxy import (
    LOCAL_PROXY_CA_COMMON_NAME,
    LOCAL_PROXY_CA_MACHINE_ENV,
    LOCAL_PROXY_NETWORK,
    LOCAL_PROXY_UPSTREAM_PORT,
    LocalProxyConfigError,
    LocalProxyRoute,
    build_route_config,
    compose_project_name_from_env_add,
    default_compose_project_name,
    ensure_proxy_network,
    ensure_proxy_on_network,
    local_dev_ca_machine_label,
    local_proxy_enabled,
    local_proxy_front_services,
    local_proxy_hostname,
    local_proxy_routes,
    local_proxy_upstream_alias,
    local_proxy_upstream_dial,
    proxy_status_lines,
    route_id,
    route_id_for_host,
    upsert_route,
    write_local_proxy_override,
)
from catalpa_tooling.local_proxy_assets import local_proxy_caddyfile_path

_DEV_INFO = {
    "site_origin": "https://ambulancia-dev.localdev.temp.build",
    "env": {"compose_project_name": "ambulancia_dev"},
}

_FULL_INFO = {
    "site_origin": "https://ambulancia-full.localdev.temp.build",
    "local_proxy": {"roles": ["stats"]},
    "env": {"compose_project_name": "ambulancia_full"},
}


def test_local_proxy_caddyfile_shipped() -> None:
    path = local_proxy_caddyfile_path()
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "local_certs" in text
    assert "admin 0.0.0.0:2019" in text
    assert "pki" in text
    assert f'root_cn "{LOCAL_PROXY_CA_COMMON_NAME} ({{$CATALPA_LOCAL_DEV_MACHINE:local}})"' in text
    assert "/catalpa-local-ca.crt" in text


def test_local_proxy_caddyfile_ca_route_sets_content_type() -> None:
    """Without a type, Android Chrome shows the CA as text instead of installing it (#168)."""
    text = local_proxy_caddyfile_path().read_text(encoding="utf-8")
    start = text.index("handle_path /catalpa-local-ca.crt {")
    block = text[start : text.index("}", start)]
    assert "header Content-Type application/x-x509-ca-cert" in block


def test_proxy_ca_instructions_include_android_notes(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import io

    from catalpa_tooling import local_proxy_ca

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(local_proxy_ca, "detect_dev_lan_ipv4", lambda: ["192.168.1.42"])
    monkeypatch.setattr(local_proxy_ca, "_print_qr", lambda url, *, file: None)
    out = io.StringIO()
    assert local_proxy_ca.print_proxy_ca_instructions(dry_run=True, file=out) == 0
    text = out.getvalue()
    assert "screen lock" in text
    assert "VPN and apps" in text
    assert "Use third-party CA certificates" in text
    assert "Security & location > Encryption & credentials > Install from storage" in text


def test_local_proxy_data_dir_respects_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert local_proxy.local_proxy_data_dir() == tmp_path / "cfg" / "catalpa" / "local-proxy"

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(local_proxy.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert (
        local_proxy.local_proxy_data_dir()
        == tmp_path / "home" / ".config" / "catalpa" / "local-proxy"
    )


def test_local_dev_ca_machine_label(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(LOCAL_PROXY_CA_MACHINE_ENV, "My Mac.local")
    assert local_dev_ca_machine_label() == "my-mac"

    monkeypatch.delenv(LOCAL_PROXY_CA_MACHINE_ENV, raising=False)
    monkeypatch.setattr(local_proxy.platform, "node", lambda: "Peters-MBP.lan")
    assert local_dev_ca_machine_label() == "peters-mbp"

    monkeypatch.setattr(local_proxy.platform, "node", lambda: "")
    monkeypatch.setattr(local_proxy.socket, "gethostname", lambda: "")
    assert local_dev_ca_machine_label() == "local"


def test_ensure_proxy_running_passes_machine_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LOCAL_PROXY_CA_MACHINE_ENV, "testbox")
    monkeypatch.setattr(local_proxy, "ensure_proxy_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "")
    monkeypatch.setattr(local_proxy, "proxy_container_exists", lambda: False)
    monkeypatch.setattr(
        local_proxy, "local_proxy_caddyfile_path", lambda: local_proxy_caddyfile_path()
    )

    captured: dict[str, list[str]] = {}

    def fake_run(cmd, **_kwargs):
        if cmd[:2] == ["docker", "run"]:
            captured["cmd"] = cmd
        import subprocess

        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)

    assert local_proxy.ensure_proxy_running() == 0
    cmd = captured["cmd"]
    assert "-e" in cmd
    assert f"{LOCAL_PROXY_CA_MACHINE_ENV}=testbox" in cmd


def test_local_proxy_enabled_default_on_local() -> None:
    assert local_proxy_enabled({"site_origin": "https://app-dev.localdev.temp.build"})
    assert not local_proxy_enabled({"local_proxy": {"enabled": False}})
    assert not local_proxy_enabled({"local_proxy": False})
    assert not local_proxy_enabled(
        {
            "docker_host": "ssh://host",
            "site_origin": "https://app-dev.localdev.temp.build",
        }
    )
    assert local_proxy_enabled(
        {
            "docker_host": "unix:///var/run/docker.sock",
            "site_origin": "https://app-full.localdev.temp.build",
        }
    )


def test_local_proxy_upstream_port_fixed() -> None:
    assert local_proxy.local_proxy_upstream_port() == LOCAL_PROXY_UPSTREAM_PORT


def test_local_proxy_hostname_from_site_origin(minimal_config: ProjectConfig) -> None:
    assert (
        local_proxy_hostname(_DEV_INFO, minimal_config, "dev")
        == "ambulancia-dev.localdev.temp.build"
    )
    assert (
        local_proxy_upstream_dial(minimal_config, "ambulancia_dev", _DEV_INFO)
        == "ambulancia_dev-proxy:80"
    )


def test_default_compose_project_name(minimal_config: ProjectConfig) -> None:
    assert default_compose_project_name(minimal_config, "dev") == "app_compose_dev"


def test_local_proxy_upstream_alias() -> None:
    assert local_proxy_upstream_alias("ambulancia_full", "caddy") == "ambulancia_full-caddy"


def test_local_proxy_custom_upstream_host(minimal_config: ProjectConfig) -> None:
    info = {
        "site_origin": "https://app-dev.localdev.temp.build",
        "local_proxy": {"upstream_host": "custom-host.example"},
        "env": {"compose_project_name": "myapp_dev"},
    }
    assert local_proxy_upstream_dial(minimal_config, "myapp_dev", info) == "custom-host.example:80"


def test_compose_project_name_from_env_add(minimal_config: ProjectConfig) -> None:
    assert compose_project_name_from_env_add({"COMPOSE_PROJECT_NAME": "from-env"}) == "from-env"
    assert (
        compose_project_name_from_env_add({}, _DEV_INFO, config=minimal_config, env_name="dev")
        == "ambulancia_dev"
    )


def test_route_id_namespaced(minimal_config: ProjectConfig) -> None:
    assert route_id(minimal_config, "dev") == "local-proxy-minimal-dev"


def test_build_route_config() -> None:
    cfg = build_route_config(
        "local-proxy-ambulancia-dev",
        "ambulancia-dev.localdev.temp.build",
        "ambulancia_dev-caddy:80",
    )
    assert cfg["@id"] == "local-proxy-ambulancia-dev"
    assert cfg["match"] == [{"host": ["ambulancia-dev.localdev.temp.build"]}]
    assert cfg["handle"][0]["upstreams"] == [{"dial": "ambulancia_dev-caddy:80"}]


def test_build_route_config_host_rewrite() -> None:
    cfg = build_route_config(
        "local-proxy-ambulancia-dev-lan-192-168-1-42",
        "ambulancia-dev.192-168-1-42.lan.localdev.temp.build",
        "ambulancia_dev-caddy:80",
        upstream_host_header="ambulancia-dev.localdev.temp.build",
    )
    assert cfg["handle"][0]["headers"]["request"]["set"]["Host"] == [
        "ambulancia-dev.localdev.temp.build"
    ]


class _FakeCaddyAdmin:
    """In-memory Caddy admin API with the behaviour measured on caddy:2-alpine (issue #110).

    - ``GET …/routes`` on a server with no list returns ``200 null``;
    - ``PATCH /id/<id>`` returns 404 for an unknown id and replaces the route otherwise;
    - ``POST …/routes`` appends, and returns 400 (rolled back) for a duplicate ``@id``;
    - ``PUT …/routes`` creates the list, and returns 409 when it already exists;
    - whole-server ``GET``/``PATCH`` are supported too, so a regression to read-modify-write
      shows up as a lost route rather than an unexpected call.

    Each call is applied under one lock, as Caddy does. ``barrier`` (when set) holds every
    caller just after its first call that reads or writes routes has been applied, until all
    callers have made theirs. So everyone has read before anyone writes: the interleaving that
    lost a route in swlt_ws2's wave 19.
    """

    SERVER = "/config/apps/http/servers/srv0"
    ROUTES = SERVER + "/routes"

    def __init__(self, routes: list[dict] | None = None, barrier=None) -> None:
        import threading

        self.server: dict = {"listen": [":443"]}
        if routes is not None:
            self.server["routes"] = routes
        self.lock = threading.Lock()
        self.barrier = barrier
        self.seen = threading.local()
        self.calls: list[tuple[str, str]] = []

    def _wait_once(self, path: str) -> None:
        if self.barrier is not None and path != "/config/apps/http/servers":
            if not getattr(self.seen, "waited", False):
                self.seen.waited = True
                self.barrier.wait(timeout=5)

    def __call__(self, method, path, *, body=None, timeout=10.0):
        result = self._apply(method, path, body)
        self._wait_once(path)
        return result

    def _apply(self, method, path, body):
        import copy
        import json

        with self.lock:
            self.calls.append((method, path))
            routes = self.server.get("routes")
            if method == "GET" and path == "/config/apps/http/servers":
                return 200, json.dumps({"srv0": {"listen": [":443"]}})
            if method == "GET" and path == self.SERVER:
                return 200, json.dumps(self.server)
            if method == "PATCH" and path == self.SERVER:
                self.server = copy.deepcopy(body)
                return 200, ""
            if method == "GET" and path == self.ROUTES:
                return 200, json.dumps(routes)
            if method == "PATCH" and path.startswith("/id/"):
                rid = path[len("/id/"):]
                for i, r in enumerate(routes or []):
                    if r.get("@id") == rid:
                        routes[i] = copy.deepcopy(body)
                        return 200, ""
                return 404, json.dumps({"error": f"unknown object ID '{rid}'"})
            if method == "POST" and path == self.ROUTES:
                if not isinstance(routes, list):
                    return 500, "cannot unmarshal object into RouteList"
                if any(r.get("@id") == body.get("@id") for r in routes):
                    return 400, "duplicate ID"
                routes.append(copy.deepcopy(body))
                return 200, ""
            if method == "PUT" and path == self.ROUTES:
                if routes is not None:
                    return 409, "key already exists: routes"
                self.server["routes"] = copy.deepcopy(body)
                return 200, ""
        raise AssertionError(f"unexpected admin call {method} {path}")

    def ids(self) -> list[str]:
        return [r["@id"] for r in self.server.get("routes") or []]


def test_upsert_route_replaces_its_own_route_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeCaddyAdmin(
        [
            {"@id": "local-proxy-ambulancia-dev", "match": [{"host": ["old"]}]},
            {"@id": "local-proxy-other-dev", "match": [{"host": ["keep"]}]},
        ]
    )
    monkeypatch.setattr(local_proxy, "_admin_request", fake)

    rc = upsert_route(
        "local-proxy-ambulancia-dev",
        "ambulancia-dev.localdev.temp.build",
        "ambulancia_dev-caddy:80",
    )

    assert rc == 0
    assert fake.ids() == ["local-proxy-ambulancia-dev", "local-proxy-other-dev"]
    assert fake.server["routes"][0]["match"] == [{"host": ["ambulancia-dev.localdev.temp.build"]}]
    assert ("PATCH", fake.SERVER) not in fake.calls, "must not rewrite the whole server block"


def test_upsert_route_creates_the_list_on_a_fresh_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bootstrap `:443 {}` server has no routes list until the first route."""
    fake = _FakeCaddyAdmin()
    monkeypatch.setattr(local_proxy, "_admin_request", fake)
    assert upsert_route("r1", "one.test", "one:80") == 0
    assert fake.ids() == ["r1"]


@pytest.mark.parametrize("existing", [None, [{"@id": "other", "match": [{"host": ["o"]}]}]])
def test_concurrent_upserts_both_survive(
    monkeypatch: pytest.MonkeyPatch, existing: list[dict] | None
) -> None:
    """#110: two `dk worktree up` runs in the same second; each must leave its route behind.

    Both callers are held until each has made its first routes call, so neither has written
    when the other reads. Read-modify-write of the server block loses one route here.
    """
    import threading

    fake = _FakeCaddyAdmin(existing, barrier=threading.Barrier(2))
    monkeypatch.setattr(local_proxy, "_admin_request", fake)
    monkeypatch.setattr(local_proxy, "_route_retry_pause", lambda attempt: None)

    results: dict[str, int] = {}

    def run(rid: str) -> None:
        results[rid] = upsert_route(rid, f"{rid}.test", f"{rid}:80")

    threads = [threading.Thread(target=run, args=(rid,)) for rid in ("wt-a", "wt-b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert results == {"wt-a": 0, "wt-b": 0}
    assert sorted(i for i in fake.ids() if i.startswith("wt-")) == ["wt-a", "wt-b"]
    if existing:
        assert "other" in fake.ids()


def test_concurrent_upserts_of_the_same_route_leave_one_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both see 404, both append; Caddy rejects the duplicate and the loser's retry PATCHes."""
    import threading

    fake = _FakeCaddyAdmin([], barrier=threading.Barrier(2))
    monkeypatch.setattr(local_proxy, "_admin_request", fake)
    monkeypatch.setattr(local_proxy, "_route_retry_pause", lambda attempt: None)
    rcs: list[int] = []
    threads = [
        threading.Thread(target=lambda: rcs.append(upsert_route("same", "same.test", "s:80")))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert rcs == [0, 0]
    assert fake.ids() == ["same"]


def test_upsert_route_retries_a_connection_caddy_dropped_mid_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under concurrent writes Caddy can close an admin connection with no reply (seen live)."""
    fake = _FakeCaddyAdmin([])
    dropped = {"n": 0}

    def flaky(method, path, *, body=None, timeout=10.0):
        if method == "POST" and dropped["n"] == 0:
            dropped["n"] += 1
            fake(method, path, body=body)  # the write lands, but the reply is lost
            raise LocalProxyConfigError("Remote end closed connection without response")
        return fake(method, path, body=body)

    monkeypatch.setattr(local_proxy, "_admin_request", flaky)
    monkeypatch.setattr(local_proxy, "_route_retry_pause", lambda attempt: None)
    assert upsert_route("r1", "one.test", "one:80") == 0
    assert fake.ids() == ["r1"], "the retry must replace, not duplicate"


def test_upsert_route_fails_loudly_when_the_route_is_missing_afterwards(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A lost write should fail the `up`, not surface later as curl exit 35."""
    fake = _FakeCaddyAdmin([])

    def forgetful(method, path, *, body=None, timeout=10.0):
        if method == "GET" and path == fake.ROUTES and fake.ids():
            return 200, "[]"  # someone else's write erased it
        return fake(method, path, body=body)

    monkeypatch.setattr(local_proxy, "_admin_request", forgetful)
    assert upsert_route("r1", "one.test", "one:80") == 1
    assert "missing after it was written" in capsys.readouterr().err


def test_local_proxy_routes_single(minimal_config: ProjectConfig) -> None:
    routes = local_proxy_routes(_DEV_INFO, minimal_config, "dev", "ambulancia_dev")
    assert routes == [
        LocalProxyRoute(
            route_id=route_id_for_host(
                minimal_config, "dev", "ambulancia-dev.localdev.temp.build"
            ),
            host="ambulancia-dev.localdev.temp.build",
            upstream_dial="ambulancia_dev-proxy:80",
        )
    ]


def test_local_proxy_routes_multi(minimal_config: ProjectConfig) -> None:
    routes = local_proxy_routes(_FULL_INFO, minimal_config, "full", "ambulancia_full")
    assert len(routes) == 2
    assert routes[0].host == "ambulancia-full.localdev.temp.build"
    assert routes[0].upstream_dial == "ambulancia_full-proxy:80"
    assert routes[1].host == "stats.ambulancia-full.localdev.temp.build"
    assert routes[1].upstream_dial == "ambulancia_full-proxy:80"


def test_local_proxy_routes_lan_expansion(
    minimal_config: ProjectConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    info = {
        **_DEV_INFO,
        "local_proxy": {"lan_access": True},
    }
    monkeypatch.setattr(local_proxy, "detect_dev_lan_ipv4", lambda: ["192.168.1.42"])
    routes = local_proxy_routes(info, minimal_config, "dev", "ambulancia_dev")
    assert len(routes) == 2
    assert routes[1].host == "ambulancia-dev.192-168-1-42.lan.localdev.temp.build"
    assert routes[1].upstream_host_header == "ambulancia-dev.localdev.temp.build"


def test_route_id_for_host(minimal_config: ProjectConfig) -> None:
    rid = route_id_for_host(minimal_config, "full", "stats.ambulancia-full.localdev.temp.build")
    assert rid.startswith("local-proxy-minimal-full-")


def test_local_proxy_front_services(minimal_config: ProjectConfig) -> None:
    services = local_proxy_front_services(minimal_config, "ambulancia_full", _FULL_INFO)
    assert services == [("proxy", "ambulancia_full-proxy")]


def test_write_local_proxy_override(
    minimal_config: ProjectConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    path = write_local_proxy_override(minimal_config, "dev", _DEV_INFO, "ambulancia_dev")
    text = path.read_text(encoding="utf-8")
    assert f"name: {LOCAL_PROXY_NETWORK}" in text
    assert "proxy:" in text
    assert "ports: !reset []" in text
    assert "ambulancia_dev-proxy" in text
    assert "ambulancia-dev" in path.name
    assert path.name.endswith(".yaml")

    wt_path = write_local_proxy_override(
        minimal_config, "dev", _DEV_INFO, "ambulancia_dev_onboarding"
    )
    assert wt_path != path
    assert path.name != wt_path.name
    assert "onboarding" in wt_path.name


def test_parse_route_id_metadata_lan_suffix() -> None:
    project, env, is_lan = local_proxy._parse_route_id_metadata(
        "local-proxy-ambulancia-dev-lan-192-168-1-185",
        "ambulancia-dev.192-168-1-185.lan.localdev.temp.build",
    )
    assert project == "ambulancia"
    assert env == "dev"
    assert is_lan is True


def test_proxy_status_lines_groups_lan_under_same_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "abc123def456")
    monkeypatch.setattr(local_proxy, "_https_server_name", lambda: "srv0")

    def fake_admin_request(method, path, *, body=None, timeout=10.0):
        if method == "GET" and path == "/config/apps/http/servers/srv0/routes":
            return 200, json.dumps(
                [
                    {
                        "@id": "local-proxy-ambulancia-dev",
                        "match": [{"host": ["ambulancia-dev.localdev.temp.build"]}],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": "ambulancia_dev-caddy:80"}],
                            }
                        ],
                    },
                    {
                        "@id": "local-proxy-ambulancia-dev-lan-192-168-1-185",
                        "match": [
                            {
                                "host": [
                                    "ambulancia-dev.192-168-1-185.lan.localdev.temp.build"
                                ]
                            }
                        ],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": "ambulancia_dev-caddy:80"}],
                            }
                        ],
                    },
                ]
            )
        raise AssertionError(f"unexpected admin call {method} {path}")

    monkeypatch.setattr(local_proxy, "_admin_request", fake_admin_request)

    lines = local_proxy.proxy_status_lines()
    assert "  ambulancia:" in lines
    assert "    dev:" in lines
    assert "      local:" in lines
    assert "      lan:" in lines


def test_proxy_status_lines_lists_live_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "abc123def456")
    monkeypatch.setattr(local_proxy, "_https_server_name", lambda: "srv0")

    def fake_admin_request(method, path, *, body=None, timeout=10.0):
        if method == "GET" and path == "/config/apps/http/servers/srv0/routes":
            return 200, json.dumps(
                [
                    {
                        "@id": "local-proxy-ambulancia-dev",
                        "match": [{"host": ["ambulancia-dev.localdev.temp.build"]}],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": "ambulancia_dev-caddy:80"}],
                            }
                        ],
                    },
                    {
                        "@id": "local-proxy-ambulancia-full-stats-ambulancia-full-localdev-temp-build",
                        "match": [{"host": ["stats.ambulancia-full.localdev.temp.build"]}],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": "ambulancia_full-caddy:80"}],
                            }
                        ],
                    },
                ]
            )
        raise AssertionError(f"unexpected admin call {method} {path}")

    monkeypatch.setattr(local_proxy, "_admin_request", fake_admin_request)

    lines = proxy_status_lines()
    assert "live sites:" in lines
    assert "      local:" in lines


def test_proxy_status_lines_groups_multi_route_lan_under_same_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "abc123def456")
    monkeypatch.setattr(local_proxy, "_https_server_name", lambda: "srv0")

    def fake_admin_request(method, path, *, body=None, timeout=10.0):
        if method == "GET" and path == "/config/apps/http/servers/srv0/routes":
            return 200, json.dumps(
                [
                    {
                        "@id": "local-proxy-catalpa-bero-dev-catalpa-bero-dev-localdev-temp-build",
                        "match": [{"host": ["catalpa-bero-dev.localdev.temp.build"]}],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": "catalpa_bero_dev-caddy:80"}],
                            }
                        ],
                    },
                    {
                        "@id": "local-proxy-catalpa-bero-dev-catalpa-bero-dev-localdev-temp-build-lan-192-168-1-185",
                        "match": [
                            {
                                "host": [
                                    "catalpa-bero-dev.192-168-1-185.lan.localdev.temp.build"
                                ]
                            }
                        ],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": "catalpa_bero_dev-caddy:80"}],
                            }
                        ],
                    },
                ]
            )
        raise AssertionError(f"unexpected admin call {method} {path}")

    monkeypatch.setattr(local_proxy, "_admin_request", fake_admin_request)

    lines = local_proxy.proxy_status_lines()
    assert lines.count("  catalpa-bero:") == 1
    assert lines.count("    dev:") == 1


# --- issue #58: a stale Caddyfile bind source must not reach `docker start` -------------------


def _mounts_json(source: str) -> str:
    import json as _json

    return _json.dumps(
        [
            {"Destination": "/data", "Source": "/home/u/.config/catalpa/local-proxy"},
            {"Destination": local_proxy.CADDYFILE_CONTAINER_PATH, "Source": source},
        ]
    )


def _stub_proxy_run(monkeypatch, tmp_path, *, mount_source: str):
    """Record docker calls for ensure_proxy_running with an existing, stopped container."""
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_mounts_json(mount_source))
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    monkeypatch.setattr(local_proxy, "ensure_proxy_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "ensure_proxy_on_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "")
    monkeypatch.setattr(local_proxy, "proxy_container_exists", lambda: True)
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: tmp_path / "ca")

    live = tmp_path / "venv" / "catalpa_tooling" / "local_proxy" / "Caddyfile"
    live.parent.mkdir(parents=True)
    live.write_text("# bundled\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: live)
    return calls, live


def test_ensure_proxy_running_recreates_when_caddyfile_mount_vanished(monkeypatch, tmp_path):
    """#58: the venv that created the container is gone, so `docker start` would fail."""
    gone = str(tmp_path / "old-venv" / "python3.12" / "catalpa_tooling" / "Caddyfile")
    calls, live = _stub_proxy_run(monkeypatch, tmp_path, mount_source=gone)

    assert local_proxy.ensure_proxy_running() == 0

    verbs = [c[:3] for c in calls]
    assert ["docker", "rm", "-f"] in verbs, "stale container must be removed, not started"
    assert not any(c[:2] == ["docker", "start"] for c in calls), "must not `docker start` a stale container"
    run_cmds = [c for c in calls if c[:2] == ["docker", "run"]]
    assert len(run_cmds) == 1
    # #183: recreated from the copy in the data dir, no longer from the venv path.
    assert f"{tmp_path / 'ca'}/" in next(a for a in run_cmds[0] if a.endswith(":/etc/caddy/Caddyfile:ro"))
    assert f"{live}:/etc/caddy/Caddyfile:ro" not in run_cmds[0]


def test_ensure_proxy_running_surfaces_a_failed_removal(monkeypatch, tmp_path, capsys):
    """A failed `docker rm -f` must not fall through to `docker run --name`.

    Doing so reports "container name already in use" and buries the real cause — the exact
    opaque-error problem this recreate path exists to fix.
    """
    gone = str(tmp_path / "old-venv" / "catalpa_tooling" / "Caddyfile")
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_mounts_json(gone))
        if cmd[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="permission denied while trying to connect"
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    monkeypatch.setattr(local_proxy, "ensure_proxy_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "ensure_proxy_on_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "")
    monkeypatch.setattr(local_proxy, "proxy_container_exists", lambda: True)
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: tmp_path / "ca")
    live = tmp_path / "venv" / "catalpa_tooling" / "local_proxy" / "Caddyfile"
    live.parent.mkdir(parents=True)
    live.write_text("# bundled\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: live)

    assert local_proxy.ensure_proxy_running() != 0
    assert not any(c[:2] == ["docker", "run"] for c in calls), "must not race a name collision"
    assert "permission denied" in capsys.readouterr().err


def test_ensure_proxy_running_starts_container_when_mount_source_is_live(monkeypatch, tmp_path):
    """A healthy stopped container is started in place — no churn for the shared proxy."""
    live = tmp_path / "venv" / "catalpa_tooling" / "local_proxy" / "Caddyfile"
    calls, _ = _stub_proxy_run(monkeypatch, tmp_path, mount_source=str(live))

    assert local_proxy.ensure_proxy_running() == 0
    assert any(c[:2] == ["docker", "start"] for c in calls)
    assert not any(c[:3] == ["docker", "rm", "-f"] for c in calls)
    assert not any(c[:2] == ["docker", "run"] for c in calls)


def test_proxy_caddyfile_mount_is_stale_ignores_a_different_live_install(monkeypatch, tmp_path):
    """Two projects sharing the machine-wide proxy must not make it bounce."""
    other = tmp_path / "other-venv" / "Caddyfile"
    other.parent.mkdir(parents=True)
    other.write_text("# bundled\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "proxy_caddyfile_mount_source", lambda: str(other))
    assert local_proxy.proxy_caddyfile_mount_is_stale() is False


def test_proxy_caddyfile_mount_source_reads_the_bind(monkeypatch):
    def fake_run(cmd, **kwargs):
        assert cmd[:2] == ["docker", "inspect"]
        return subprocess.CompletedProcess(cmd, 0, stdout=_mounts_json("/venv/Caddyfile"))

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    assert local_proxy.proxy_caddyfile_mount_source() == "/venv/Caddyfile"


def test_proxy_caddyfile_mount_source_is_none_when_inspect_fails(monkeypatch):
    monkeypatch.setattr(
        local_proxy,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=""),
    )
    assert local_proxy.proxy_caddyfile_mount_source() is None
    assert local_proxy.proxy_caddyfile_mount_is_stale() is False


# --- the local proxy is a local-machine feature: refuse a remote Docker engine ----------------


@pytest.mark.parametrize(
    "endpoint,is_local",
    [
        ("", True),  # default socket
        ("unix:///var/run/docker.sock", True),
        ("unix:///Users/x/.docker/run/docker.sock", True),
        ("npipe:////./pipe/docker_engine", True),
        ("/var/run/docker.sock", True),  # bare path, no scheme
        ("tcp://localhost:2375", True),
        ("tcp://127.0.0.1:2375", True),
        ("tcp://[::1]:2375", True),
        ("ssh://deploy@prod.example.com", False),
        ("tcp://10.0.0.5:2375", False),
        ("tcp://prod.example.com:2376", False),
        ("weird://whatever", False),  # unknown scheme is remote: guessing wrong is expensive
    ],
)
def test_docker_endpoint_is_local(endpoint, is_local) -> None:
    assert local_proxy.docker_endpoint_is_local(endpoint) is is_local


def test_effective_docker_endpoint_asks_the_docker_cli(monkeypatch) -> None:
    """The CLI resolves DOCKER_HOST / DOCKER_CONTEXT / active context; one env var does not."""
    seen: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="ssh://deploy@prod\n")

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    assert local_proxy.effective_docker_endpoint() == "ssh://deploy@prod"
    assert seen[0][:3] == ["docker", "context", "inspect"]


def test_effective_docker_endpoint_falls_back_to_env(monkeypatch) -> None:
    """If the CLI cannot answer, do not block the user — fall back rather than guess remote."""
    monkeypatch.setattr(
        local_proxy,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom"),
    )
    monkeypatch.setenv("DOCKER_HOST", "ssh://deploy@prod")
    assert local_proxy.effective_docker_endpoint() == "ssh://deploy@prod"
    monkeypatch.delenv("DOCKER_HOST")
    assert local_proxy.effective_docker_endpoint() == ""


def _remote_endpoint(monkeypatch, endpoint: str = "ssh://deploy@prod") -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["docker", "context", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=endpoint + "\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    return calls


def test_ensure_proxy_running_refuses_a_remote_engine(monkeypatch, capsys) -> None:
    """`dk <env> up` and `worktree up` reach this too, so the guard lives on the function.

    Against a remote engine the staleness probe checks the wrong filesystem, so a healthy shared
    proxy would be force-recreated with a Caddyfile path the engine does not have.
    """
    calls = _remote_endpoint(monkeypatch)
    assert local_proxy.ensure_proxy_running() != 0
    assert not any(c[:2] == ["docker", "run"] for c in calls)
    assert not any(c[:3] == ["docker", "rm", "-f"] for c in calls)
    err = capsys.readouterr().err
    assert "remote Docker engine" in err and "ssh://deploy@prod" in err


def test_stop_proxy_refuses_a_remote_engine(monkeypatch) -> None:
    calls = _remote_endpoint(monkeypatch)
    assert local_proxy.stop_proxy() != 0
    assert not any(c[:2] == ["docker", "stop"] for c in calls)
    assert not any(c[:3] == ["docker", "rm", "-f"] for c in calls)


def test_local_engine_is_not_refused(monkeypatch) -> None:
    _remote_endpoint(monkeypatch, endpoint="unix:///var/run/docker.sock")
    assert local_proxy.require_local_docker_endpoint(action="test") == 0


@pytest.mark.parametrize("sub", ["up", "down", "status", "trust", "ca"])
def test_cmd_proxy_refuses_a_remote_engine(monkeypatch, sub) -> None:
    """Every subcommand, read-only ones included: `status` would report on the wrong machine."""
    import argparse

    from catalpa_tooling import local_proxy_cli

    monkeypatch.setattr(
        local_proxy_cli,
        "require_local_docker_endpoint",
        lambda *, action: 1,
    )
    for name in ("ensure_proxy_running", "stop_proxy", "print_proxy_status"):
        monkeypatch.setattr(
            local_proxy_cli,
            name,
            lambda *a, **k: (_ for _ in ()).throw(AssertionError(f"{name} ran against a remote engine")),
        )
    ns = argparse.Namespace(proxy_command=sub, dry_run=False)
    assert local_proxy_cli.cmd_proxy(ns) == 1


def test_cmd_proxy_refuses_even_with_dry_run(monkeypatch, capsys) -> None:
    """The endpoint is wrong, not the action — describing what it would do is not useful."""
    import argparse

    from catalpa_tooling import local_proxy_cli

    _remote_endpoint(monkeypatch)
    monkeypatch.setattr(
        local_proxy_cli, "require_local_docker_endpoint", local_proxy.require_local_docker_endpoint
    )
    ns = argparse.Namespace(proxy_command="up", dry_run=True)
    assert local_proxy_cli.cmd_proxy(ns) == 1
    assert "refusing" in capsys.readouterr().err


def test_stack_engine_env_overrides_ambient_docker_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proxy follows the stack's engine, not whatever the shell exports (#96)."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/some-other-engine.sock")

    with local_proxy.stack_engine_env({"DOCKER_HOST": ""}):
        assert local_proxy.os.environ["DOCKER_HOST"] == ""

    assert local_proxy.os.environ["DOCKER_HOST"] == "unix:///tmp/some-other-engine.sock"


def test_stack_engine_env_restores_unset_docker_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DOCKER_HOST", raising=False)

    with local_proxy.stack_engine_env({"DOCKER_HOST": "ssh://root@example"}):
        assert local_proxy.os.environ["DOCKER_HOST"] == "ssh://root@example"

    assert "DOCKER_HOST" not in local_proxy.os.environ


def test_stack_engine_env_leaves_ambient_alone_without_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``dk proxy`` has no environment context, so the ambient engine is kept."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/ambient.sock")

    for env_add in (None, {}, {"SITE_ORIGIN": "https://x.test"}):
        with local_proxy.stack_engine_env(env_add):
            assert local_proxy.os.environ["DOCKER_HOST"] == "unix:///tmp/ambient.sock"


def test_sync_for_compose_action_looks_for_proxy_on_the_stack_engine(
    monkeypatch: pytest.MonkeyPatch,
    minimal_config: ProjectConfig,
) -> None:
    """Regression for #96: ``dk dev up`` must not probe a second engine for the proxy."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/some-other-engine.sock")
    seen: list[str | None] = []

    def _record(**_: object) -> int:
        seen.append(local_proxy.os.environ.get("DOCKER_HOST"))
        return 0

    monkeypatch.setattr(local_proxy, "ensure_proxy_network", _record)
    monkeypatch.setattr(local_proxy, "ensure_proxy_running", _record)
    monkeypatch.setattr(local_proxy, "wait_for_proxy_admin", lambda **_: True)
    monkeypatch.setattr(local_proxy, "upsert_route", lambda *a, **k: 0)
    monkeypatch.setattr(local_proxy, "print_local_proxy_url", lambda *a, **k: None)
    monkeypatch.setattr(local_proxy, "print_ca_trust_hint", lambda *a, **k: None)

    rc = local_proxy.sync_local_proxy_for_compose_action(
        _DEV_INFO,
        minimal_config,
        "dev",
        ["up", "-d"],
        {"DOCKER_HOST": "", "compose_project_name": "ambulancia_dev"},
    )

    assert rc == 0
    assert seen == ["", ""]
    assert local_proxy.os.environ["DOCKER_HOST"] == "unix:///tmp/some-other-engine.sock"


# --- issues #183 / #70: Caddyfile mount lives in the data dir; running proxies are checked ------


def _running_proxy(monkeypatch, tmp_path, *, mount_source: str):
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_mounts_json(mount_source))
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    monkeypatch.setattr(local_proxy, "require_local_docker_endpoint", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "ensure_proxy_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "ensure_proxy_on_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "abc123")
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: tmp_path / "ca")
    live = tmp_path / "venv" / "Caddyfile"
    live.parent.mkdir(parents=True)
    live.write_text("# bundled\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: live)
    return calls, live


def test_running_proxy_with_vanished_mount_is_reported_not_torn_down(monkeypatch, tmp_path, capsys):
    calls, _ = _running_proxy(monkeypatch, tmp_path, mount_source=str(tmp_path / "gone" / "Caddyfile"))
    assert local_proxy.ensure_proxy_running() == 0
    err = capsys.readouterr().err
    assert "missing or is not a file" in err and "dk proxy down" in err
    assert not any(c[:2] in (["docker", "rm"], ["docker", "run"]) for c in calls)


def test_running_proxy_with_live_identical_mount_is_silent(monkeypatch, tmp_path, capsys):
    _, live = _running_proxy(monkeypatch, tmp_path, mount_source="")
    monkeypatch.setattr(local_proxy, "proxy_caddyfile_mount_source", lambda: str(live))
    assert local_proxy.ensure_proxy_running() == 0
    assert capsys.readouterr().err == ""


def test_healthy_old_container_with_live_venv_mount_is_not_recreated(monkeypatch, tmp_path, capsys):
    """Upgrade case (#183 Q2): an old, unlabelled proxy with a live but different venv file."""
    old = tmp_path / "old-venv" / "Caddyfile"
    old.parent.mkdir(parents=True)
    old.write_text(local_proxy_caddyfile_path().read_text(encoding="utf-8") + "# older\n", encoding="utf-8")
    calls, _ = _running_proxy(monkeypatch, tmp_path, mount_source=str(old))
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", local_proxy_caddyfile_path)
    assert local_proxy.ensure_proxy_running() == 0
    assert not any(c[:2] in (["docker", "rm"], ["docker", "run"], ["docker", "stop"]) for c in calls)
    # A compose `up` stays quiet about a content difference (#66 churn) ...
    assert capsys.readouterr().err == ""
    # ... `dk proxy up` says it, and that it does not matter.
    assert local_proxy.ensure_proxy_running(note_mismatch=True) == 0
    err = capsys.readouterr().err
    assert "different bootstrap Caddyfile" in err and "nothing needs doing" in err


def test_mismatch_note_names_a_difference_in_what_python_relies_on(monkeypatch, tmp_path, capsys):
    shipped = local_proxy_caddyfile_path().read_text(encoding="utf-8")
    old = tmp_path / "old" / "Caddyfile"
    old.parent.mkdir()
    old.write_text(
        shipped.replace("Catalpa Local Dev Root", "Old Root").replace("admin 0.0.0.0:2019", "admin 127.0.0.1:2019"),
        encoding="utf-8",
    )
    _running_proxy(monkeypatch, tmp_path, mount_source=str(old))
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", local_proxy_caddyfile_path)
    note = local_proxy.proxy_caddyfile_mismatch_note()
    assert "root_cn" in note and "admin bind" in note and "CA download path" not in note


def test_mismatch_note_is_silent_for_identical_content(monkeypatch, tmp_path):
    copy = tmp_path / "copy" / "Caddyfile"
    copy.parent.mkdir()
    copy.write_text(local_proxy_caddyfile_path().read_text(encoding="utf-8"), encoding="utf-8")
    _running_proxy(monkeypatch, tmp_path, mount_source=str(copy))
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", local_proxy_caddyfile_path)
    assert local_proxy.proxy_caddyfile_mismatch_note() is None


def test_shipped_caddyfile_matches_what_the_python_side_relies_on():
    """#70: root_cn, the admin bind and the CA download path are assumed by Python code."""
    got = local_proxy._caddyfile_coupling(local_proxy_caddyfile_path().read_text(encoding="utf-8"))
    assert got == local_proxy.expected_caddyfile_coupling()
    assert got["admin bind"].endswith(":" + local_proxy.LOCAL_PROXY_ADMIN_URL.rsplit(":", 1)[1])


def test_concurrent_installs_of_the_same_caddyfile_are_safe(monkeypatch, tmp_path):
    import threading

    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: tmp_path / "ca")
    src = tmp_path / "Caddyfile"
    src.write_text("same\n" * 500, encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: src)
    # Distinct temp names per writer, as two processes would have (pid differs).
    counter = iter(range(1000))
    monkeypatch.setattr(local_proxy.os, "getpid", lambda: next(counter))
    results: list[Path] = []
    threads = [threading.Thread(target=lambda: results.append(local_proxy.install_bundled_caddyfile())) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(set(results)) == 1
    assert results[0].read_text(encoding="utf-8") == src.read_text(encoding="utf-8")
    assert [p.name for p in (tmp_path / "ca").iterdir()] == [results[0].name], "no temp files left"


def _ca_export(monkeypatch, tmp_path, *, mount_source, cp_rc):
    """Run export_proxy_ca_to_data_dir with a faked docker (inspect reports ``mount_source``)."""
    from catalpa_tooling import local_proxy_ca

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=_mounts_json(mount_source))
        if cmd[:2] == ["docker", "cp"]:
            return subprocess.CompletedProcess(cmd, cp_rc)
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(local_proxy, "run_cmd", fake_run)
    monkeypatch.setattr(local_proxy_ca, "run_cmd", fake_run)
    monkeypatch.setattr(local_proxy_ca, "proxy_container_id", lambda: "abc123")
    monkeypatch.setattr(local_proxy_ca, "local_proxy_data_dir", lambda: tmp_path / "ca")
    return local_proxy_ca.export_proxy_ca_to_data_dir(), calls


def test_export_proxy_ca_explains_a_failed_cp_with_the_vanished_mount(monkeypatch, tmp_path, capsys):
    out, calls = _ca_export(monkeypatch, tmp_path, mount_source=str(tmp_path / "gone"), cp_rc=1)
    assert out is None
    err = capsys.readouterr().err
    assert "missing or is not a file" in err and "dk proxy down" in err and "None" not in err
    assert err.count("missing or is not a file") == 1
    assert [c[:2] for c in calls].index(["docker", "cp"]) < [c[:2] for c in calls].index(["docker", "inspect"])


def test_export_proxy_ca_is_not_blocked_by_a_wrong_mount_verdict(monkeypatch, tmp_path, capsys):
    """A working proxy whose host-path check is wrong (VM-side path) must still export."""
    out, calls = _ca_export(monkeypatch, tmp_path, mount_source="/run/desktop/mnt/host/x/Caddyfile", cp_rc=0)
    assert out == tmp_path / "ca" / "ca-root.crt"
    assert not any(c[:2] == ["docker", "inspect"] for c in calls)
    assert capsys.readouterr().err == ""


def test_directory_at_the_mount_source_counts_as_missing(monkeypatch, tmp_path):
    """Docker creates a directory at a missing bind source; that is not a usable Caddyfile."""
    stray = tmp_path / "stray"
    stray.mkdir()
    _running_proxy(monkeypatch, tmp_path, mount_source=str(stray))
    problem = local_proxy.proxy_caddyfile_mount_problem()
    assert problem and "not a file" in problem and "remove it by hand" in problem
    assert local_proxy.proxy_caddyfile_mount_is_stale() is True


def test_failed_install_leaves_no_temp_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: tmp_path / "ca")
    src = tmp_path / "Caddyfile"
    src.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: src)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(local_proxy.os, "replace", boom)
    assert local_proxy.install_bundled_caddyfile() == src
    assert list((tmp_path / "ca").iterdir()) == []


def test_new_proxy_mounts_the_data_dir_copy_not_the_venv_file(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr(local_proxy, "run_cmd", lambda cmd, **k: calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, stdout=""))
    monkeypatch.setattr(local_proxy, "require_local_docker_endpoint", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "ensure_proxy_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "")
    monkeypatch.setattr(local_proxy, "proxy_container_exists", lambda: False)
    monkeypatch.setattr(local_proxy, "wait_for_proxy_to_stay_up", lambda **_: True)
    data = tmp_path / "ca"
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: data)
    venv_file = tmp_path / "venv" / "Caddyfile"
    venv_file.parent.mkdir(parents=True)
    venv_file.write_text("# bundled\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: venv_file)

    assert local_proxy.ensure_proxy_running() == 0
    run = next(c for c in calls if c[:2] == ["docker", "run"])
    mount = next(a for a in run if a.endswith(":/etc/caddy/Caddyfile:ro"))
    src = Path(mount.split(":/etc/caddy")[0])
    assert src.parent == data and src != venv_file
    assert src.read_text(encoding="utf-8") == "# bundled\n"
    assert str(venv_file) not in mount


def test_install_bundled_caddyfile_keys_by_content_and_never_overwrites(monkeypatch, tmp_path):
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: tmp_path / "ca")
    a = tmp_path / "a"
    a.write_text("one\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: a)
    first = local_proxy.install_bundled_caddyfile()
    inode = first.stat().st_ino
    a.write_text("two\n", encoding="utf-8")
    second = local_proxy.install_bundled_caddyfile()
    assert first != second and first.read_text(encoding="utf-8") == "one\n"
    a.write_text("one\n", encoding="utf-8")
    assert local_proxy.install_bundled_caddyfile() == first and first.stat().st_ino == inode


def test_install_bundled_caddyfile_falls_back_when_data_dir_unwritable(monkeypatch, tmp_path, capsys):
    blocker = tmp_path / "ca"
    blocker.write_text("a file, so mkdir fails", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: blocker)
    bundled = tmp_path / "Caddyfile"
    bundled.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: bundled)
    assert local_proxy.install_bundled_caddyfile() == bundled
    err = capsys.readouterr().err
    assert "mounting the bundled one" in err and str(blocker) in err and "venv" in err


def test_ensure_proxy_running_mounts_the_fallback_path_when_data_dir_is_unwritable(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr(local_proxy, "run_cmd", lambda cmd, **k: calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, stdout=""))
    monkeypatch.setattr(local_proxy, "require_local_docker_endpoint", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "ensure_proxy_network", lambda **_: 0)
    monkeypatch.setattr(local_proxy, "proxy_container_id", lambda: "")
    monkeypatch.setattr(local_proxy, "proxy_container_exists", lambda: False)
    monkeypatch.setattr(local_proxy, "wait_for_proxy_to_stay_up", lambda **_: True)
    blocker = tmp_path / "ca"
    blocker.write_text("file", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_data_dir", lambda: blocker)
    bundled = tmp_path / "venv" / "Caddyfile"
    bundled.parent.mkdir()
    bundled.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(local_proxy, "local_proxy_caddyfile_path", lambda: bundled)
    # mkdir of the data dir in ensure_proxy_running itself would fail first; the fallback path
    # is only reachable when mkdir succeeds but the copy fails.
    monkeypatch.setattr(local_proxy.Path, "mkdir", lambda self, **k: None)
    try:
        local_proxy.ensure_proxy_running()
    except OSError:
        pass
    run = next((c for c in calls if c[:2] == ["docker", "run"]), None)
    assert run is not None and f"{bundled}:/etc/caddy/Caddyfile:ro" in run
