"""Tests for cloud-config template rendering."""

from catalpa_tooling.cloud_config.render import (
    DEFAULT_TIMEZONE,
    DOCKER_GROUP_GID,
    bootstrap_template_path,
    render_droplet_bootstrap,
)


def test_bootstrap_template_path_exists() -> None:
    path = bootstrap_template_path()
    assert path.is_file()
    assert path.name == "droplet-bootstrap.yaml"


def test_render_droplet_bootstrap_starts_with_cloud_config() -> None:
    text = render_droplet_bootstrap()
    assert text.startswith("#cloud-config\n")


def test_render_droplet_bootstrap_timezone() -> None:
    text = render_droplet_bootstrap(timezone="Pacific/Auckland")
    assert "timezone: Pacific/Auckland" in text


def test_render_droplet_bootstrap_default_timezone() -> None:
    text = render_droplet_bootstrap()
    assert f"timezone: {DEFAULT_TIMEZONE}" in text


def test_render_droplet_bootstrap_docker_ce() -> None:
    text = render_droplet_bootstrap()
    assert "download.docker.com" in text
    assert "docker-ce" in text
    assert "docker-compose-plugin" in text


def test_render_droplet_bootstrap_ssh_hardening() -> None:
    text = render_droplet_bootstrap()
    assert "PasswordAuthentication no" in text
    assert "ssh_pwauth: false" in text


def test_render_droplet_bootstrap_ufw() -> None:
    text = render_droplet_bootstrap()
    assert "ufw allow OpenSSH" in text
    assert "ufw --force enable" in text


def test_render_droplet_bootstrap_unattended_reboot() -> None:
    text = render_droplet_bootstrap()
    assert 'Unattended-Upgrade::Automatic-Reboot "true"' in text
    assert 'Unattended-Upgrade::Automatic-Reboot-Time "07:00"' in text


def test_render_droplet_bootstrap_unattended_docker_origin() -> None:
    text = render_droplet_bootstrap()
    assert "53catalpa-unattended-docker.conf" in text
    assert "origin=Docker,archive=${distro_codename}" in text


def test_docker_group_has_a_fixed_id_before_docker_is_installed() -> None:
    """Docker's package keeps a `docker` group that exists, so the group is made first, with the
    ID a compose render assumes for a host `host create` built (docker_group_gid)."""
    import yaml

    text = render_droplet_bootstrap()
    cmds = [c for c in yaml.safe_load(text)["runcmd"] if isinstance(c, str)]
    group = f"groupadd --system --gid {DOCKER_GROUP_GID} docker"
    install = next(i for i, c in enumerate(cmds) if c.startswith("apt-get install") and "docker-ce" in c)
    assert group in cmds and cmds.index(group) < install
    assert "{docker_gid}" not in text
    assert 100 <= DOCKER_GROUP_GID < 1000  # system range, above the static one
    assert DOCKER_GROUP_GID == 900  # docs/ZABBIX_PRIVILEGES.md names it; change both together
