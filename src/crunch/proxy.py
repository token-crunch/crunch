"""Egress proxy sidecar for per-run API endpoint allowlisting."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from crunch.dockerio import DockerClient, Mount
from crunch.errors import ConfigError

_PROXY_TAG = "crunch-proxy:1"
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9.-]+$")


@dataclass(frozen=True, slots=True)
class ProxyHandle:
    network: str
    container: str
    proxy_url: str


def render_filter_file(allowed_domains: Sequence[str]) -> str:
    """Render tinyproxy filter lines with anchored host regexes."""
    lines: list[str] = []
    for domain in allowed_domains:
        if not _DOMAIN_RE.fullmatch(domain):
            msg = f"invalid proxy allowlist domain: {domain!r}"
            raise ConfigError(msg)
        escaped = domain.replace(".", r"\.")
        lines.append(f"^{escaped}$")
    return "\n".join(lines) + ("\n" if lines else "")


def _extra_hosts_for_domains(
    allowed_domains: Sequence[str],
    docker: DockerClient,
) -> tuple[str, ...]:
    return tuple(f"{domain}:{docker.resolve_domain_ipv4(domain)}" for domain in allowed_domains)


def render_tinyproxy_conf(filter_path: str) -> str:
    """Render tinyproxy configuration for the crunch sidecar."""
    return f'Port 8888\nFilterDefaultDeny Yes\nFilter "{filter_path}"\nConnectPort 443\n'


def _proxy_image_context() -> tuple[Path, Path]:
    dockerfile = Path(__file__).resolve().parents[2] / "images" / "proxy" / "Dockerfile"
    return dockerfile.parent, dockerfile


def start_proxy(
    run_id: str,
    allowed_domains: Sequence[str],
    docker: DockerClient,
    scratch_dir: Path,
) -> ProxyHandle:
    """Start the tinyproxy sidecar on an internal network and return connection info."""
    context_dir, dockerfile = _proxy_image_context()
    if not docker.image_exists(_PROXY_TAG):
        docker.build_image(context_dir, _PROXY_TAG, dockerfile=dockerfile)

    network = f"crunch-net-{run_id}"
    container = f"crunch-proxy-{run_id}"
    docker.remove_container(container)
    docker.remove_network(network)
    docker.create_network(network, internal=True)

    scratch_dir.mkdir(parents=True, exist_ok=True)
    filter_host_path = scratch_dir / "filter"
    conf_host_path = scratch_dir / "tinyproxy.conf"
    filter_mount_path = "/etc/crunch/filter"
    filter_host_path.write_text(render_filter_file(allowed_domains), encoding="utf-8")
    conf_host_path.write_text(
        render_tinyproxy_conf(filter_mount_path),
        encoding="utf-8",
    )

    docker.run_container(
        _PROXY_TAG,
        [],
        name=container,
        mounts=[
            Mount(source=conf_host_path, target="/etc/crunch/tinyproxy.conf", read_only=True),
            Mount(source=filter_host_path, target=filter_mount_path, read_only=True),
        ],
        network="bridge",
        additional_networks=(network,),
        extra_hosts=_extra_hosts_for_domains(allowed_domains, docker),
        detach=True,
    )

    ip = docker.container_ip(container, network)
    return ProxyHandle(network=network, container=container, proxy_url=f"http://{ip}:8888")


def stop_proxy(handle: ProxyHandle, docker: DockerClient) -> None:
    """Tear down the proxy container and internal network (idempotent)."""
    docker.remove_container(handle.container)
    docker.remove_network(handle.network)
