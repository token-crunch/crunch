"""Subprocess wrapper around the docker CLI."""

from __future__ import annotations

import subprocess
import tempfile
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, cast

from crunch.errors import DockerError


@dataclass(frozen=True, slots=True)
class Mount:
    source: Path
    target: str
    read_only: bool = False


def _selinux_enabled() -> bool:
    return Path("/sys/fs/selinux/enforce").exists()


def _mount_spec(mount: Mount) -> str:
    options: list[str] = []
    if mount.read_only:
        options.append("ro")
    if _selinux_enabled():
        options.append("z")
    spec = f"{mount.source}:{mount.target}"
    if options:
        spec += ":" + ",".join(options)
    return spec


@dataclass(frozen=True, slots=True)
class DockerRunResult:
    exit_code: int
    timed_out: bool
    duration_seconds: float


class DockerClient:
    def __init__(self, binary: str = "docker") -> None:
        self._binary = binary
        self._egress_network: str | None = None

    def _egress_network_name(self) -> str:
        if self._egress_network is None:
            for candidate in ("bridge", "podman"):
                if self._run(["network", "inspect", candidate], check=False).returncode == 0:
                    self._egress_network = candidate
                    break
            else:
                self._egress_network = "bridge"
        return self._egress_network

    def _resolve_network_name(self, name: str) -> str:
        if name == "bridge":
            return self._egress_network_name()
        return name

    def image_exists(self, tag: str) -> bool:
        result = self._run(["image", "inspect", tag], check=False)
        return result.returncode == 0

    def version(self) -> subprocess.CompletedProcess[bytes]:
        """Run ``docker version`` to verify the daemon is reachable."""
        return self._run(["version"], check=False)

    def build_image(self, context_dir: Path, tag: str, dockerfile: Path | None = None) -> None:
        argv = ["build", "-t", tag]
        if dockerfile is not None:
            argv.extend(["-f", str(dockerfile)])
        argv.append(str(context_dir))
        self._run_checked(argv)

    def pull_image(self, ref: str) -> None:
        self._run_checked(["pull", ref])

    def resolve_domain_ipv4(self, domain: str) -> str:
        """Resolve a domain to an IPv4 address using the container runtime DNS."""
        result = self._run(
            [
                "run",
                "--rm",
                "--network",
                self._egress_network_name(),
                "alpine:3.20",
                "sh",
                "-c",
                (
                    f"nslookup {domain} 2>/dev/null | "
                    "awk '/^Name: / {name=$2} /^Address: / && $2 !~ /:/ {print $2; exit}'"
                ),
            ],
            check=False,
        )
        ip = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
        if result.returncode == 0 and ip and ip[0]:
            return ip[0]
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        msg = f"could not resolve domain {domain!r}: {stderr or 'lookup failed'}"
        raise DockerError(msg)

    def create_network(self, name: str, *, internal: bool) -> None:
        self.remove_network(name)
        argv = ["network", "create", name]
        if internal:
            argv.insert(2, "--internal")
        self._run_checked(argv)

    def remove_network(self, name: str) -> None:
        self._run(["network", "rm", "-f", name], check=False)

    def container_logs(self, name: str) -> str:
        """Return accumulated stdout/stderr from a container."""
        result = self._run(["logs", name], check=False)
        if result.returncode != 0:
            return ""
        return result.stdout.decode("utf-8", errors="replace")

    def container_running(self, name: str) -> bool:
        result = self._run(
            ["inspect", "-f", "{{.State.Running}}", name],
            check=False,
        )
        if result.returncode != 0:
            return False
        return result.stdout.decode("utf-8").strip().lower() == "true"

    def container_ip(self, name: str, network: str) -> str:
        result = self._run_checked(
            [
                "inspect",
                "-f",
                f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}',
                name,
            ]
        )
        ip = result.stdout.decode("utf-8").strip()
        if not ip:
            msg = f"container {name!r} has no IP on network {network!r}"
            raise DockerError(msg)
        return ip

    def run_container(
        self,
        image: str,
        command: Sequence[str],
        *,
        name: str,
        mounts: Sequence[Mount] = (),
        env: Mapping[str, str] | None = None,
        network: str | None = None,
        additional_networks: Sequence[str] = (),
        workdir: str | None = None,
        memory: str | None = None,
        cpus: float | None = None,
        pids_limit: int | None = None,
        timeout_seconds: int | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
        detach: bool = False,
        extra_hosts: Sequence[str] = (),
    ) -> DockerRunResult:
        argv = self._build_run_argv(
            image=image,
            command=command,
            name=name,
            mounts=mounts,
            network=network,
            additional_networks=additional_networks,
            extra_hosts=extra_hosts,
            workdir=workdir,
            memory=memory,
            cpus=cpus,
            pids_limit=pids_limit,
            detach=detach,
        )
        env_file = self._append_env_args(argv, env)
        try:
            return self._invoke_run(
                argv,
                name=name,
                detach=detach,
                timeout_seconds=timeout_seconds,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
            )
        finally:
            if env_file is not None:
                env_file.unlink(missing_ok=True)

    def kill_container(self, name: str) -> None:
        self._run(["kill", name], check=False)

    def remove_container(self, name: str) -> None:
        self._run(["rm", "-f", name], check=False)

    def _append_env_args(self, argv: list[str], env: Mapping[str, str] | None) -> Path | None:
        if not env:
            return None
        env_file = self._write_env_file(env)
        argv.extend(["--env-file", str(env_file)])
        for key in env:
            argv.extend(["--env", key])
        return env_file

    def _invoke_run(
        self,
        argv: list[str],
        *,
        name: str,
        detach: bool,
        timeout_seconds: int | None,
        stdout_path: Path | None,
        stderr_path: Path | None,
    ) -> DockerRunResult:
        started = time.monotonic()
        with self._run_output_handles(stdout_path, stderr_path, detach=detach) as handles:
            stdout_handle, stderr_handle = handles
            try:
                proc = subprocess.run(  # noqa: S603  # argv built from validated config; shell=False always
                    [self._binary, *argv],
                    stdout=cast(IO[Any], stdout_handle),
                    stderr=cast(IO[Any], stderr_handle),
                    check=False,
                    timeout=None if detach else timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                self.kill_container(name)
                return DockerRunResult(
                    exit_code=-1,
                    timed_out=True,
                    duration_seconds=time.monotonic() - started,
                )
            result = DockerRunResult(
                exit_code=proc.returncode,
                timed_out=False,
                duration_seconds=time.monotonic() - started,
            )
            if detach and proc.returncode != 0:
                stderr = (
                    proc.stderr.decode("utf-8", errors="replace").strip() if proc.stderr else ""
                )
                raise DockerError(stderr or f"docker {' '.join(argv)} failed")
            return result

    @contextmanager
    def _run_output_handles(
        self,
        stdout_path: Path | None,
        stderr_path: Path | None,
        *,
        detach: bool,
    ) -> Generator[tuple[int | IO[Any], int | IO[Any]], None, None]:
        if stdout_path is not None and not detach:
            stdout_handle: int | IO[Any] = stdout_path.open("wb")
        else:
            stdout_handle = subprocess.DEVNULL
        if stderr_path is not None and not detach:
            stderr_handle: int | IO[Any] = stderr_path.open("wb")
        else:
            stderr_handle = subprocess.DEVNULL
        try:
            yield stdout_handle, stderr_handle
        finally:
            if not isinstance(stdout_handle, int):
                stdout_handle.close()
            if not isinstance(stderr_handle, int):
                stderr_handle.close()

    def _build_run_argv(
        self,
        *,
        image: str,
        command: Sequence[str],
        name: str,
        mounts: Sequence[Mount],
        network: str | None,
        additional_networks: Sequence[str] = (),
        workdir: str | None,
        memory: str | None,
        cpus: float | None,
        pids_limit: int | None,
        detach: bool,
        extra_hosts: Sequence[str] = (),
    ) -> list[str]:
        argv: list[str] = ["run", "--name", name]
        if detach:
            argv.append("--detach")
        for host in extra_hosts:
            argv.extend(["--add-host", host])
        argv.extend(["--network", "none" if network is None else network])
        for extra_network in additional_networks:
            argv.extend(["--network", self._resolve_network_name(extra_network)])
        for mount in mounts:
            argv.extend(["-v", _mount_spec(mount)])
        if workdir is not None:
            argv.extend(["--workdir", workdir])
        if memory is not None:
            argv.extend(["--memory", memory])
        if cpus is not None:
            argv.extend(["--cpus", str(cpus)])
        if pids_limit is not None:
            argv.extend(["--pids-limit", str(pids_limit)])
        argv.append(image)
        argv.extend(command)
        return argv

    def _write_env_file(self, env: Mapping[str, str]) -> Path:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as handle:
            for key, value in env.items():
                handle.write(f"{key}={value}\n")
            return Path(handle.name)

    def _run_checked(self, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        result = self._run(args, check=False)
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            raise DockerError(stderr or f"docker {' '.join(args)} failed")
        return result

    def _run(self, args: Sequence[str], *, check: bool) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603  # argv built from validated config; shell=False always
            [self._binary, *args],
            capture_output=True,
            check=check,
        )
