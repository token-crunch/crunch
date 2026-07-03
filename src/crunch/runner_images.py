"""Docker image preparation for run attempts."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from crunch.agents.base import AgentAdapter
from crunch.dockerio import DockerClient
from crunch.errors import CrunchError
from crunch.taskspec import Task


def ensure_task_image(task: Task, docker: DockerClient) -> str:
    """Build or pull the task environment image and return its tag or ref."""
    env = task.environment
    if env.dockerfile is not None:
        dockerfile_bytes = env.dockerfile.read_bytes()
        digest = hashlib.sha256(dockerfile_bytes).hexdigest()[:12]
        tag = f"crunch-task:{task.task_id}-{digest}"
        if not docker.image_exists(tag):
            docker.build_image(task.task_dir, tag, dockerfile=env.dockerfile)
        return tag
    if env.image is not None:
        if not docker.image_exists(env.image):
            docker.pull_image(env.image)
        return env.image
    raise CrunchError("task environment must specify dockerfile or image")


def ensure_combined_image(task_image: str, adapter: AgentAdapter, docker: DockerClient) -> str:
    """Build the combined task+agent image when missing and return its tag."""
    install_script = adapter.install_script()
    script_hash = hashlib.sha256(install_script.encode()).hexdigest()[:12]
    image_id = _task_image_id(task_image)
    tag = f"crunch-run:{image_id[:12]}-{adapter.config.name}-{script_hash}"
    if docker.image_exists(tag):
        return tag

    with tempfile.TemporaryDirectory(prefix="crunch-combined-") as tmp:
        build_dir = Path(tmp)
        (build_dir / "install-agent.sh").write_text(install_script, encoding="utf-8")
        dockerfile = (
            f"FROM {task_image}\n"
            "COPY install-agent.sh /opt/crunch/install-agent.sh\n"
            "RUN bash /opt/crunch/install-agent.sh && rm /opt/crunch/install-agent.sh\n"
        )
        (build_dir / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        docker.build_image(build_dir, tag)
    return tag


def _task_image_id(task_image: str) -> str:
    if task_image.startswith("crunch-task:"):
        return task_image.removeprefix("crunch-task:")
    return hashlib.sha256(task_image.encode()).hexdigest()[:12]
