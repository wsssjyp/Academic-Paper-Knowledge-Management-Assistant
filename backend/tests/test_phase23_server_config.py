"""Validate generated control-plane config without Docker or credentials."""
import importlib.util
from pathlib import Path
import tomllib
import pytest

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("sandbox_start", ROOT / "deploy/sandbox/start_server.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_private_config_and_sdk_version_port_range():
    template = (ROOT / "deploy/sandbox/server.toml").read_text()
    rendered = module.runtime_config(template, {"SANDBOX_API_KEY": "x" * 48, "SANDBOX_STORAGE_ROOT": "/srv/paper-acceptance"})
    config = tomllib.loads(rendered)
    assert config["server"]["api_key"] == "x" * 48
    assert config["docker"]["publish_host"] == "172.17.0.1"
    assert config["docker"]["port_range_max"] - config["docker"]["port_range_min"] >= 100
    assert config["storage"]["allowed_host_paths"] == ["/srv/paper-acceptance"]


def test_desktop_keeps_loopback_listener_and_explicit_host_gateway():
    config = tomllib.loads(module.runtime_config((ROOT / "deploy/sandbox/server.toml").read_text(), {
        "SANDBOX_API_KEY": "x" * 48, "SANDBOX_STORAGE_ROOT": "/srv/paper-acceptance",
        "SANDBOX_DOCKER_DESKTOP": "true"}))
    assert config["docker"]["publish_host"] == "127.0.0.1"
    assert config["docker"]["host_ip"] == "host.docker.internal"


@pytest.mark.parametrize("env", [{}, {"SANDBOX_API_KEY": "x" * 48, "SANDBOX_STORAGE_ROOT": "/"},
    {"SANDBOX_API_KEY": "x" * 48, "SANDBOX_STORAGE_ROOT": "/srv/private", "SANDBOX_BRIDGE_IP": "0.0.0.0"}])
def test_invalid_config_fails_closed(env):
    with pytest.raises(ValueError):
        module.runtime_config((ROOT / "deploy/sandbox/server.toml").read_text(), env)


def test_workspace_backup_preserves_source_and_refuses_overwrite(tmp_path):
    backup_spec = importlib.util.spec_from_file_location("workspace_backup", ROOT / "deploy/sandbox/backup_workspace.py")
    backup_module = importlib.util.module_from_spec(backup_spec)
    backup_spec.loader.exec_module(backup_module)
    source = tmp_path / "original"
    source.mkdir()
    (source / "main.tex").write_text("saved data")
    destination = tmp_path / "backup"
    copied = backup_module.backup(source, destination)
    assert copied == backup_module.manifest(source) == backup_module.manifest(destination)
    assert (tmp_path / "backup.manifest.json").is_file()
    with pytest.raises(ValueError):
        backup_module.backup(source, destination)
    with pytest.raises(ValueError):
        backup_module.backup(source, source / "nested")
