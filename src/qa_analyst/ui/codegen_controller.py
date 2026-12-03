"""Explicit local Playwright Codegen recording, isolated from script execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import atexit
import hashlib
import importlib.util
import ipaddress
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Any, Callable, MutableMapping
from urllib.parse import urlsplit
from uuid import uuid4

from src.qa_analyst.automation.codegen_validation import CodegenValidationResult, validate_codegen_draft
from src.qa_analyst.automation.configuration import AutomationConfigurationError, resolve_environment
from src.qa_analyst.automation.configuration_models import AutomationConfiguration
from src.qa_analyst.automation.models import SourceIdentity
from src.qa_analyst.automation.provenance import ApprovalBinding, capture_approval_binding
from src.qa_analyst.generation.review_queue import ReviewQueueService


CODEGEN_RECORDING = "qa_codegen_recording"
MAX_CAPTURED_CODE_BYTES = 200_000
_RUNNING: dict[str, "_Runtime"] = {}


def _terminate_all_recordings() -> None:
    for recording_id in tuple(_RUNNING):
        _cleanup(recording_id, terminate=True)


atexit.register(_terminate_all_recordings)


class CodegenError(ValueError):
    """Safe Codegen setup or capture failure."""


class RecordingStatus(str, Enum):
    RECORDING = "Recording"
    DRAFT_READY = "Draft ready for review"
    UNAVAILABLE = "Unavailable"
    FAILED = "Failed"


@dataclass(frozen=True)
class CodegenDraft:
    """A Codegen artifact tied to one uploaded source row, never auto-approved."""

    recording_id: str
    source_identity: SourceIdentity
    source_fingerprint: str
    url_fingerprint: str
    target_origin: tuple[str, str, int]
    approval_binding: ApprovalBinding = field(repr=False)
    status: RecordingStatus
    code: str = ""
    validation: CodegenValidationResult | None = None
    message: str = ""


@dataclass
class _Runtime:
    process: subprocess.Popen
    temporary_directory: tempfile.TemporaryDirectory
    output_path: Path
    error_path: Path


def url_origin(url: str) -> tuple[str, str, int]:
    """Return a normalized HTTP(S) origin, rejecting credentials and URL tricks."""
    if not isinstance(url, str) or not url or any(char.isspace() or ord(char) < 32 for char in url):
        raise CodegenError("Enter a valid HTTP(S) URL without credentials, query, or fragment.")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
        normalized = hostname.encode("idna").decode("ascii").casefold().rstrip(".") if hostname else ""
    except (ValueError, UnicodeError, AttributeError):
        raise CodegenError("Enter a valid HTTP(S) URL without credentials, query, or fragment.") from None
    if (parsed.scheme.casefold() not in {"http", "https"} or not normalized
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.netloc.endswith(":") or "\\" in url):
        raise CodegenError("Enter a valid HTTP(S) URL without credentials, query, or fragment.")
    if any(label in {"prod", "production"} for label in re.split(r"[^a-z0-9]+", normalized)):
        raise CodegenError("Codegen is blocked for production-marked hostnames.")
    return parsed.scheme.casefold(), normalized, port or (443 if parsed.scheme.casefold() == "https" else 80)


def is_local_codegen_target(url: str) -> bool:
    """Treat loopback hosts and reserved test domains as local-only targets."""
    _, hostname, _ = url_origin(url)
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return hostname.endswith((".test", ".invalid", ".example")) or hostname in {"test", "invalid", "example"}


def validate_codegen_target(
    url: str,
    *,
    authorized_nonproduction: bool,
    configuration: AutomationConfiguration | None = None,
    environment_id: str | None = None,
) -> tuple[str, str, int]:
    """Require local target or explicit non-production consent; enforce any supplied host policy."""
    origin = url_origin(url)
    if not is_local_codegen_target(url) and not authorized_nonproduction:
        raise CodegenError("Confirm that this is an authorized non-production target before opening Codegen.")
    if configuration and configuration.environments:
        if not environment_id:
            raise CodegenError("Select a configured environment for the Codegen target.")
        profile = next((item for item in configuration.environments if item.environment_id == environment_id), None)
        if (profile is None or profile.execution.allow_production or profile.execution.execution_enabled
                or any(label in {"prod", "production"} for text in (profile.name, profile.environment_id)
                       for label in text.casefold().replace("_", ".").replace("-", ".").split("."))):
            raise CodegenError("The selected environment is unavailable for Codegen.")
        try:
            resolved = resolve_environment(configuration, environment_id, environ={profile.base_url_environment_variable: url})
        except AutomationConfigurationError:
            raise CodegenError("The Codegen URL does not match the selected environment host policy.") from None
        if (resolved.hostname, resolved.port or (443 if url.startswith("https:") else 80)) != (origin[1], origin[2]):
            raise CodegenError("The Codegen URL does not match the selected environment host policy.")
    return origin


def start_codegen_recording(
    state: MutableMapping[str, Any],
    *,
    url: str,
    source_identity: SourceIdentity,
    source_fingerprint: str,
    authorized_nonproduction: bool,
    review_queue: ReviewQueueService,
    configuration: AutomationConfiguration | None = None,
    environment_id: str | None = None,
    popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
) -> CodegenDraft:
    """Launch Python-target Codegen only after an explicit UI request."""
    if state.get(CODEGEN_RECORDING) and state[CODEGEN_RECORDING].status is RecordingStatus.RECORDING:
        raise CodegenError("Finish or discard the current Codegen recording before starting another.")
    origin = validate_codegen_target(
        url, authorized_nonproduction=authorized_nonproduction,
        configuration=configuration, environment_id=environment_id,
    )
    config = configuration or AutomationConfiguration()
    approval_binding = capture_approval_binding(review_queue, source_identity, config)
    if approval_binding is None:
        raise CodegenError("The selected source row is no longer centrally approved. Refresh review status before recording.")
    if importlib.util.find_spec("playwright") is None:
        draft = CodegenDraft(
            uuid4().hex, source_identity, source_fingerprint, _hash(url), origin, approval_binding,
            RecordingStatus.UNAVAILABLE,
            message="Playwright for Python is not installed in the environment running Streamlit.",
        )
        state[CODEGEN_RECORDING] = draft
        return draft

    temporary_directory = tempfile.TemporaryDirectory(prefix="qa-codegen-")
    root = Path(temporary_directory.name)
    try:
        root.chmod(0o700)
        output_path = root / "recording.py"
        error_path = root / "codegen-errors.log"
        recording_id = uuid4().hex
        command = [sys.executable, "-m", "playwright", "codegen", "--target=python",
                   "--browser=chromium", f"--output={output_path}", url]
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with error_path.open("w", encoding="utf-8") as error_file:
            process = popen_factory(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=error_file, shell=False, close_fds=True,
                start_new_session=(os.name != "nt"), creationflags=flags,
            )
        _RUNNING[recording_id] = _Runtime(process, temporary_directory, output_path, error_path)
    except (OSError, ValueError, subprocess.SubprocessError):
        temporary_directory.cleanup()
        raise CodegenError("Playwright Codegen could not be started. Check the local Playwright browser installation.") from None
    draft = CodegenDraft(
        recording_id, source_identity, source_fingerprint, _hash(url), origin, approval_binding,
        RecordingStatus.RECORDING,
        message="Codegen opened on the Streamlit host. Interact with the test site, then close the Inspector to finish.",
    )
    state[CODEGEN_RECORDING] = draft
    return draft


def refresh_codegen_recording(state: MutableMapping[str, Any]) -> CodegenDraft | None:
    """Read newly captured source without revealing process or filesystem details."""
    draft = state.get(CODEGEN_RECORDING)
    if not isinstance(draft, CodegenDraft):
        return None
    runtime = _RUNNING.get(draft.recording_id)
    if runtime is None:
        return draft
    # Poll before reading so a recording finalised at exit is never missed.
    process_running = runtime.process.poll() is None
    code = _read_output(runtime.output_path)
    if process_running and not code:
        return draft
    if code:
        validation = validate_codegen_draft(code, _origin_url(draft.target_origin))
        refreshed = CodegenDraft(
            draft.recording_id, draft.source_identity, draft.source_fingerprint,
            draft.url_fingerprint, draft.target_origin, draft.approval_binding,
            RecordingStatus.RECORDING if process_running else RecordingStatus.DRAFT_READY,
            code, validation,
            "Recording is still open; close the Playwright Inspector to finish." if process_running
            else "Recording is a draft linked to this source row. It remains unapproved.",
        )
        if not process_running:
            _cleanup(draft.recording_id)
        state[CODEGEN_RECORDING] = refreshed
        return refreshed
    if not process_running:
        _cleanup(draft.recording_id)
        failed = CodegenDraft(
            draft.recording_id, draft.source_identity, draft.source_fingerprint,
            draft.url_fingerprint, draft.target_origin, draft.approval_binding, RecordingStatus.FAILED,
            message="Codegen ended without a readable Python recording. Check Playwright and Chromium installation.",
        )
        state[CODEGEN_RECORDING] = failed
        return failed
    return draft


def discard_codegen_recording(state: MutableMapping[str, Any]) -> None:
    """Stop an active local Codegen process and remove its temporary files."""
    draft = state.pop(CODEGEN_RECORDING, None)
    if isinstance(draft, CodegenDraft):
        _cleanup(draft.recording_id, terminate=True)


def codegen_approval_is_current(
    draft: CodegenDraft,
    review_queue: ReviewQueueService,
    configuration: AutomationConfiguration | None = None,
) -> bool:
    """Recheck current status, snapshot and approval event before draft display."""
    current = capture_approval_binding(
        review_queue, draft.source_identity, configuration or AutomationConfiguration(),
    )
    return current is not None and current == draft.approval_binding


def _read_output(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_CAPTURED_CODE_BYTES:
            return ""
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _cleanup(recording_id: str, *, terminate: bool = False) -> None:
    runtime = _RUNNING.pop(recording_id, None)
    if runtime is None:
        return
    if terminate and runtime.process.poll() is None:
        try:
            if os.name == "nt":
                runtime.process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(runtime.process.pid, signal.SIGTERM)
        except (OSError, ProcessLookupError, AttributeError):
            runtime.process.terminate()
        try:
            runtime.process.wait(timeout=3)
        except (subprocess.TimeoutExpired, OSError):
            runtime.process.kill()
    runtime.temporary_directory.cleanup()


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _origin_url(origin: tuple[str, str, int]) -> str:
    scheme, host, port = origin
    default = 443 if scheme == "https" else 80
    suffix = "" if port == default else f":{port}"
    return f"{scheme}://{host}{suffix}/"
