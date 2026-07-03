"""Exception hierarchy for the crunch harness."""

from __future__ import annotations


class CrunchError(Exception):
    """Base exception for all crunch errors."""


class ConfigError(CrunchError):
    """Configuration file or value is invalid."""


class TaskValidationError(CrunchError):
    """Task manifest failed validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__(", ".join(errors))


class WaveStateError(CrunchError):
    """Wave lifecycle state transition or lookup failed."""


class DockerError(CrunchError):
    """Docker CLI invocation failed."""


class AgentInvocationError(CrunchError):
    """Agent adapter failed to run or parse output."""


class ApiError(CrunchError):
    """Upstream API returned an error."""


class VerifierError(CrunchError):
    """Verifier execution failed as infrastructure error."""


class DuplicateRunError(CrunchError):
    """Attempted to insert a duplicate run record."""


class UnknownAgentKindError(CrunchError):
    """No adapter registered for the requested agent kind."""


class WorkspaceError(CrunchError):
    """Git workspace materialization or manipulation failed."""


class SecretLeakError(CrunchError):
    """Export bundle still contains a detectable secret."""
