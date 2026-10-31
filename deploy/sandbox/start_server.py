"""Create a private runtime config without committing control-plane credentials."""
import json
import os
from pathlib import Path
import tomllib


def runtime_config(template: str, environment: dict[str, str]) -> str:
    secret = environment.get("SANDBOX_API_KEY", "")
    root = environment.get("SANDBOX_STORAGE_ROOT", "")
    if len(secret) < 32:
        raise ValueError("SANDBOX_API_KEY must contain at least 32 characters")
    if not root.startswith("/") or ".." in root.split("/") or root in {"/", "/tmp"}:
        raise ValueError("SANDBOX_STORAGE_ROOT must be a dedicated absolute Linux path")
    result = template.replace('host = "127.0.0.1"', 'host = "0.0.0.0"', 1)
    result = result.replace('"REPLACE_WITH_PRIVATE_CONTROL_PLANE_KEY"', json.dumps(secret))
    result = result.replace('"/srv/paper-workspaces"', json.dumps(root))
    # Bind execd only to Docker's private bridge; SDK clients use server proxy.
    bridge = environment.get("SANDBOX_BRIDGE_IP", "172.17.0.1")
    import ipaddress
    address = ipaddress.IPv4Address(bridge)
    if not address.is_private or address.is_unspecified or address.is_loopback:
        raise ValueError("SANDBOX_BRIDGE_IP must identify the private Docker bridge")
    desktop = environment.get("SANDBOX_DOCKER_DESKTOP", "false").lower() == "true"
    # Desktop publishes ports on the Windows host, not the VM bridge address.
    # Keep listeners on loopback and proxy from the control container via its
    # explicit host gateway. Linux deployments retain the private bridge bind.
    publish_host = "127.0.0.1" if desktop else bridge
    proxy_host = "host.docker.internal" if desktop else bridge
    result = result.replace('publish_host = "127.0.0.1"',
        'publish_host = ' + json.dumps(publish_host) + '\nhost_ip = ' + json.dumps(proxy_host))
    parsed = tomllib.loads(result)
    assert parsed["storage"]["allowed_host_paths"] == [root]
    return result


if __name__ == "__main__":
    target = Path("/srv/opensandbox/runtime.toml")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(runtime_config(Path("/opt/paper/server.toml").read_text(), dict(os.environ)))
    target.chmod(0o600)
    os.execvp("opensandbox-server", ["opensandbox-server", "--config", str(target)])
