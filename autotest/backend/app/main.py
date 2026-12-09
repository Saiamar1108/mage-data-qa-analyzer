"""FastAPI application: REST API for the dashboard + run artifacts.

There is no authentication: the API answers only client addresses inside AUTOTEST_ALLOWED_CLIENTS (internal
ranges only; default this machine), see app/netaccess.py and docs/ENGINEERING_PLAN.md, Phase 7g. Errors always have the shape
``{"error": {"code", "message", "details"?, "request_id"}}``; state-changing actions are written to the
audit log.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import backup, connections, migrations, monitor, sheets
from .scheduler import Scheduler, ScheduleStore, validate_cadence
from .config import get_settings
from .db import AuditLog, Store
from .jobs import QueueFull, RunBusy
from .logs import configure_logging, request_id_var
from .netaccess import ClientPolicy
from .models import Category, ReviewStatus, TestCase, TestStep
from .pipeline import Pipeline
from .quality import enrich
from .safety import UnsafeTargetError
from .credentials import CredentialError, CredentialStore
from .sessions import SessionError, SessionManager, SessionVault
from .steps import normalize, requires_writes, review_issues
from .worker import Worker

configure_logging()
log = logging.getLogger("autotest.api")

settings = get_settings()
CLIENTS = ClientPolicy.from_env()  # a public range in the settings stops the server here, before it listens
DB_PATH = settings.data_dir / "autotest.sqlite3"
store = Store(DB_PATH)  # applies pending migrations
audit = AuditLog(DB_PATH)
vault = SessionVault(settings.data_dir / "sessions")
credentials = CredentialStore(DB_PATH, vault)
sessions = SessionManager(DB_PATH, vault, headless=os.getenv("AUTOTEST_LOGIN_HEADLESS") == "1",
                          credentials=credentials, context_options=settings.context_options())
pipeline = Pipeline(settings, store, sessions)
sessions.recover_interrupted()
RUNS_DIR = settings.data_dir / "runs"
RUNS_DIR.mkdir(exist_ok=True)

EMBEDDED_WORKER = os.getenv("AUTOTEST_EMBEDDED_WORKER", "1") != "0"
SCHEDULER_ON = os.getenv("AUTOTEST_SCHEDULER", "1") != "0"
schedules = ScheduleStore(DB_PATH)


def _monitor_status(check_targets: bool = True) -> dict:
    return monitor.status(store=store, schedules=schedules, queue=pipeline.queue, data_dir=settings.data_dir,
                          db_path=DB_PATH, gemini_configured=settings.gemini_configured, scheduler_on=SCHEDULER_ON,
                          check_targets=check_targets)


scheduler = Scheduler(pipeline, schedules, settings.data_dir, alerts=lambda: _monitor_status()["alerts"])


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """The embedded worker keeps local development to one process; production can run
    ``python -m app.worker`` separately and set AUTOTEST_EMBEDDED_WORKER=0."""
    worker = Worker(pipeline).start() if EMBEDDED_WORKER else None
    _app.state.worker = worker
    if SCHEDULER_ON:
        scheduler.start()
    yield
    scheduler.stop()
    if worker:
        worker.stop()


app = FastAPI(title="AutoTest prototype", version="0.3.0", lifespan=lifespan)
UI_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173",
              *[o.strip().rstrip("/") for o in os.getenv("AUTOTEST_ALLOWED_ORIGINS", "").split(",") if o.strip()]]
app.add_middleware(CORSMiddleware, allow_origins=UI_ORIGINS, allow_methods=["*"], allow_headers=["*"])

# There is no authentication (product decision), so the API must at least not be reachable *through the user's
# browser* by other websites:
# * Host allowlist: a DNS-rebinding page (evil.example re-pointed to 127.0.0.1) sends its own Host name.
# * Origin check on state-changing requests: a cross-site <form method=post> needs no CORS preflight.
ALLOWED_HOSTS = {h.strip().lower() for h in os.getenv("AUTOTEST_ALLOWED_HOSTS", "localhost,127.0.0.1,::1").split(",")
                 if h.strip()}
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Artifacts are served from the API's origin. The report has no scripts; everything else (saved page DOM,
# logs) is the *target site's* content and must never run here: inert, sandboxed, no network.
CSP_REPORT = ("default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; base-uri 'none'; "
              "form-action 'none'; frame-ancestors 'none'")
CSP_ARTIFACT = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'"


def _host_name(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def _request_refusal(request: Request) -> str | None:
    refused = CLIENTS.refusal(request.client.host if request.client else None,
                              request.headers.get("x-forwarded-for"))
    if refused:
        return refused
    host = request.headers.get("host", "")
    if _host_name(host) not in ALLOWED_HOSTS:
        return "Host not allowed (set AUTOTEST_ALLOWED_HOSTS to serve AutoTest under another name)."
    if request.method.upper() in _UNSAFE_METHODS:
        origin = request.headers.get("origin")
        if origin is not None:
            same = origin.split("://", 1)[-1].lower() == host.lower()
            if origin.rstrip("/") not in UI_ORIGINS and not same:
                return "Cross-site request refused (Origin not allowed)."
        elif request.headers.get("sec-fetch-site") == "cross-site":
            return "Cross-site request refused."
    return None


# ---- errors ------------------------------------------------------------------------------
_CODES = {400: "bad_request", 401: "unauthenticated", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
          409: "conflict", 422: "validation_failed", 429: "rate_limited", 500: "internal_error", 503: "not_ready"}


def _error(status: int, message: str, details=None) -> JSONResponse:
    body = {"code": _CODES.get(status, "error"), "message": message, "request_id": request_id_var.get()}
    if details is not None:
        body["details"] = details
    return JSONResponse({"error": body}, status_code=status)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    detail = exc.detail
    if isinstance(detail, dict):
        return _error(exc.status_code, detail.get("message", "Request failed."), detail.get("details"))
    return _error(exc.status_code, str(detail))


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    fields = [{"field": ".".join(str(p) for p in e.get("loc", [])[1:]), "message": e.get("msg", "")}
              for e in exc.errors()]
    return _error(422, "The request is not valid.", {"fields": fields})


@app.exception_handler(Exception)
async def _unexpected(request: Request, exc: Exception):
    log.exception("Unhandled error")  # details stay in the server log; the client gets the request id
    return _error(500, "Internal error. Quote the request id when reporting it.")


def fail(status: int, message: str, details=None):
    raise HTTPException(status, {"message": message, "details": details} if details is not None else message)


# ---- request context and access log ---------------------------------------------------------
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


@app.middleware("http")
async def _request_context(request: Request, call_next):
    incoming = request.headers.get("x-request-id", "")
    rid = incoming if _SAFE_ID.match(incoming) else uuid.uuid4().hex[:16]
    request_id_var.set(rid)
    start = time.perf_counter()
    refusal = _request_refusal(request)
    try:
        if refusal:
            log.warning("refused request: %s", refusal)
            response = _error(403, refusal)
        else:
            response = await call_next(request)
    except Exception:
        log.exception("Unhandled error")
        response = _error(500, "Internal error. Quote the request id when reporting it.")
    response.headers["X-Request-ID"] = rid
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    log.info("request", extra={"method": request.method, "path": request.url.path,  # never the query string
                               "status": response.status_code,
                               "duration_ms": round((time.perf_counter() - start) * 1000, 1)})
    return response


def _ip(request: Request) -> str:
    ip = CLIENTS.client_address(request.client.host if request.client else None, request.headers.get("x-forwarded-for"))
    return str(ip) if ip else "?"


def _audit(request: Request, action: str, **kw) -> None:
    audit.record(action, ip=_ip(request), request_id=request_id_var.get(), **kw)


# ---- request models ----------------------------------------------------------------------
class NewRun(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    authorized: bool = False
    ai_mode: Literal["gemini", "heuristic"] = "heuristic"
    max_screens: int | None = Field(default=None, ge=1, le=500)
    # "full": explore every page, then probe every safe control and record what it visibly changes
    coverage: Literal["standard", "full"] = "standard"
    session_id: str | None = Field(default=None, max_length=64)
    # Approved write mode: same-origin path patterns where state-changing requests are allowed.
    write_scope: list[str] = Field(default_factory=list, max_length=20)
    # read_only | scope (write_scope paths) | test_env (create anything; edit/delete only AutoTest's own records)
    write_mode: Literal["read_only", "scope", "test_env"] | None = None
    test_env_confirmed: bool = False  # the person confirmed the site is a test environment
    seed_paths: list[str] = Field(default_factory=list, max_length=10)  # extra start paths, e.g. /cart


class NewSession(BaseModel):
    name: str = Field(default="", max_length=60)
    login_url: str = Field(min_length=8, max_length=2000)
    authorized: bool = False


class CredentialField(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    value: str | None = Field(default=None, max_length=4000)  # None on update: keep the stored value
    secret: bool = False


class NewCredential(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    purpose: str = Field(default="Login", max_length=40)
    login_url: str | None = Field(default=None, max_length=2000)
    authorized: bool = False
    fields: list[CredentialField] = Field(min_length=1, max_length=20)


class CredentialUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    fields: list[CredentialField] = Field(min_length=1, max_length=20)


class ConnectionLink(BaseModel):
    credential_id: str | None = Field(default=None, max_length=64)  # None unlinks


class CaseUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    priority: Literal["P", ""] | None = None
    category: Category | None = None
    expected_result: str | None = Field(default=None, max_length=1000)
    status: ReviewStatus | None = None
    steps: list[TestStep] | None = Field(default=None, max_length=20)
    functionality: str | None = Field(default=None, max_length=60)
    preconditions: list[str] | None = Field(default=None, max_length=10)
    evidence: str | None = Field(default=None, max_length=1000)
    test_data: list[str] | None = Field(default=None, max_length=20)
    objective: str | None = Field(default=None, max_length=300)
    severity: Literal["critical", "major", "minor", "trivial"] | None = None


class BulkStatus(BaseModel):
    status: ReviewStatus
    ids: list[str] | None = Field(default=None, max_length=1000)  # None = all cases in the run


# ---- health ------------------------------------------------------------------------------
@app.get("/api/health")
def health():
    """Liveness: the process is serving requests. Public; reveals nothing about the deployment."""
    return {"ok": True}


@app.get("/api/ready")
def ready():
    """Readiness: database reachable and fully migrated, data directory writable, browser installed."""
    checks: dict[str, bool] = {}
    try:
        store.ping()
        checks["database"] = True
    except Exception:  # noqa: BLE001
        checks["database"] = False
    try:
        checks["migrations"] = migrations.current_version(DB_PATH) == migrations.LATEST
    except Exception:  # noqa: BLE001
        checks["migrations"] = False
    probe = settings.data_dir / f".ready-{uuid.uuid4().hex[:8]}"
    try:
        probe.write_text("ok")
        probe.unlink()
        checks["data_dir_writable"] = True
    except OSError:
        checks["data_dir_writable"] = False
    checks["disk_space"] = shutil.disk_usage(settings.data_dir).free > 200 * 1024 * 1024
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
        cache = Path(os.getenv("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
        linux_cache = Path.home() / ".cache/ms-playwright"
        checks["chromium"] = any(p.exists() and any(p.glob("chromium*")) for p in (cache, linux_cache))
    except ImportError:
        checks["chromium"] = False
    ok = all(checks.values())
    return JSONResponse({"ready": ok, "checks": checks}, status_code=200 if ok else 503)


@app.get("/api/config")
def config():
    return {"gemini_configured": settings.gemini_configured, "gemini_model": settings.gemini_model,
            "max_screens": settings.max_screens, "max_screens_full": settings.max_screens_full}


@app.get("/api/audit")
def audit_log(limit: int = 200):
    return audit.list(max(1, min(limit, 1000)))


# ---- runs --------------------------------------------------------------------------------
def _run_or_404(run_id: int) -> dict:
    run = store.get_run(run_id)
    if not run:
        fail(404, "Run not found")
    job = pipeline.queue.active(run_id)
    run["busy"] = job is not None
    run["job"] = {k: job.get(k) for k in ("id", "kind", "state", "position", "cancel_requested", "started_at")} \
        if job else None
    return run


@app.get("/api/runs")
def list_runs():
    return store.list_runs()


@app.post("/api/runs", status_code=201)
def create_run(body: NewRun, request: Request):
    try:
        run_id = pipeline.start(body.url, body.authorized, body.ai_mode, body.max_screens,
                                session_id=body.session_id or None, write_scope=body.write_scope,
                                seed_paths=body.seed_paths, coverage=body.coverage, write_mode=body.write_mode,
                                test_env_confirmed=body.test_env_confirmed)
    except (UnsafeTargetError, ValueError) as exc:
        _audit(request, "run_create", outcome="rejected", detail={"reason": str(exc)[:200]})
        fail(400, str(exc))
    except QueueFull as exc:
        fail(429, str(exc))
    _audit(request, "run_create", target=f"run:{run_id}",
           detail={"ai_mode": body.ai_mode, "write_scope": bool(body.write_scope), "session": bool(body.session_id),
                   "write_mode": body.write_mode or ("scope" if body.write_scope else "read_only")})
    return _run_or_404(run_id)


@app.get("/api/runs/{run_id}")
def get_run(run_id: int, request: Request):
    """The whole run. The page asks every 1.5 s while a run is active; when nothing changed since its last copy
    (same version, same job state) it gets 304 Not Modified instead of a rebuilt response of several MB."""
    run = _run_or_404(run_id)
    tag = 'W/"' + hashlib.sha256(json.dumps([run.get("version"), run["job"]], default=str).encode()).hexdigest()[:24] + '"'
    headers = {"ETag": tag, "Cache-Control": "no-cache"}  # the browser always asks; the answer may be 304
    if tag in [t.strip() for t in (request.headers.get("if-none-match") or "").split(",")]:
        return Response(status_code=304, headers=headers)
    run["screens"] = [s.model_dump(exclude={"aria_snapshot"}) for s in store.get_screens(run_id)]
    run["test_cases"] = [c.model_dump() for c in store.get_test_cases(run_id)]
    run["results"] = [r.model_dump() for r in store.get_results(run_id)]
    return JSONResponse(jsonable_encoder(run), headers=headers)


# ---- scheduled runs ---------------------------------------------------------------------------------
class ScheduleBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["rerun", "full"]
    enabled: bool = True
    cadence: dict
    run_id: int | None = None  # rerun: the reviewed run whose approved cases are run again
    url: str | None = Field(default=None, max_length=2000)  # full: as for a new run
    ai_mode: Literal["rule", "gemini"] = "rule"
    coverage: Literal["standard", "full"] = "full"
    write_mode: Literal["read_only", "test_env"] = "read_only"
    test_env_confirmed: bool = False
    authorized: bool = False
    seed_paths: list[str] = Field(default_factory=list, max_length=10)
    auto_approve: bool = False
    credential_id: str | None = None


def _schedule_config(body: ScheduleBody) -> dict:
    if body.credential_id and not credentials.get(body.credential_id):
        fail(400, "That saved login does not exist.")
    if body.kind == "rerun":
        run = store.get_run(body.run_id or 0) if body.run_id else None
        if not run:
            fail(400, "A re-run schedule needs an existing run (run_id).")
        if not any(c.status == ReviewStatus.APPROVED and c.automation != "manual" for c in store.get_test_cases(run["id"])):
            fail(400, f"Run {run['id']} has no approved automated test cases.")
        return {"run_id": run["id"], "credential_id": body.credential_id}
    if not body.url or not body.authorized:
        fail(400, "A full-run schedule needs the site URL and the authorization confirmation.")
    if body.write_mode == "test_env" and not body.test_env_confirmed:
        fail(400, "Test-environment mode needs the test-environment confirmation.")
    if body.ai_mode == "gemini" and not settings.gemini_configured:
        fail(400, "Gemini is not configured (GEMINI_API_KEY).")
    return {"url": body.url, "ai_mode": body.ai_mode, "coverage": body.coverage, "write_mode": body.write_mode,
            "test_env_confirmed": body.test_env_confirmed, "authorized": True, "seed_paths": body.seed_paths,
            "auto_approve": body.auto_approve, "credential_id": body.credential_id}


def _schedule_or_404(sid: int) -> dict:
    sch = schedules.get(sid)
    if not sch:
        fail(404, "Schedule not found")
    return sch


@app.get("/api/schedules")
def list_schedules():
    return schedules.list()


@app.post("/api/schedules", status_code=201)
def create_schedule(body: ScheduleBody, request: Request):
    try:
        cadence = validate_cadence(body.cadence)
    except ValueError as exc:
        fail(400, str(exc))
    sch = schedules.create(body.name.strip(), body.kind, cadence, _schedule_config(body), body.enabled)
    _audit(request, "schedule_create", target=f"schedule:{sch['id']}", detail={"kind": body.kind, "when": sch["when"]})
    return sch


@app.put("/api/schedules/{sid}")
def update_schedule(sid: int, body: ScheduleBody, request: Request):
    _schedule_or_404(sid)
    try:
        cadence = validate_cadence(body.cadence)
    except ValueError as exc:
        fail(400, str(exc))
    from .scheduler import _iso, _now, next_after
    sch = schedules.update(sid, name=body.name.strip(), kind=body.kind, enabled=body.enabled, cadence=cadence,
                           config=_schedule_config(body), next_run_at=_iso(next_after(cadence, _now())))
    _audit(request, "schedule_update", target=f"schedule:{sid}", detail={"enabled": body.enabled})
    return sch


@app.delete("/api/schedules/{sid}")
def delete_schedule(sid: int, request: Request):
    _schedule_or_404(sid)
    schedules.delete(sid)
    _audit(request, "schedule_delete", target=f"schedule:{sid}")
    return {"ok": True}


@app.post("/api/schedules/{sid}/run", status_code=202)
def run_schedule_now(sid: int, request: Request):
    _schedule_or_404(sid)
    try:
        scheduler.run_now(sid)
    except RuntimeError as exc:
        fail(409, str(exc))
    _audit(request, "schedule_run_now", target=f"schedule:{sid}")
    return _schedule_or_404(sid)


@app.post("/api/runs/{run_id}/rerun", status_code=201)
def rerun(run_id: int, request: Request):
    """Run the approved cases of this run again, as a new run, against the application as it is now."""
    _run_or_404(run_id)
    try:
        new_id = pipeline.rerun(run_id, note="started by hand")
        pipeline.execute(new_id)
    except (ValueError, RuntimeError) as exc:
        fail(400, str(exc))
    except QueueFull as exc:
        fail(429, str(exc))
    _audit(request, "run_rerun", target=f"run:{new_id}", detail={"from": run_id})
    return _run_or_404(new_id)


# ---- monitoring and backups ------------------------------------------------------------------------
@app.get("/api/monitor")
def monitor_status():
    return _monitor_status()


@app.get("/api/backups")
def list_backups():
    return backup.list_backups(settings.data_dir)


@app.post("/api/backups", status_code=201)
def create_backup(request: Request):
    man = backup.create(settings.data_dir, reason="dashboard")
    schedules.set_state("backup_last_result", {"ok": man["ok"], "name": man["name"],
                                               "at": man["created_at"]})
    _audit(request, "backup_create", target=f"backup:{man['name']}", outcome="ok" if man["ok"] else "failed")
    return man


# ---- forms that need connection details (field names and credential ids only, never values) --------
@app.get("/api/runs/{run_id}/connections")
def run_connections(run_id: int):
    run = _run_or_404(run_id)
    saved = credentials.list()
    names = {c["id"]: c["name"] for c in saved}
    out = []
    for raw in run.get("connections") or []:
        form = connections.ConnectionForm(**raw)
        out.append({**form.model_dump(), "credential_name": names.get(form.credential_id or ""),
                    "credential_missing": bool(form.credential_id and form.credential_id not in names),
                    "purpose": connections.guess_purpose(form),
                    "suggestions": connections.suggestions(form, saved)})
    return out


@app.post("/api/runs/{run_id}/connections/{key}")
def link_run_connection(run_id: int, key: str, body: ConnectionLink, request: Request):
    run = _run_or_404(run_id)
    if run["busy"]:
        fail(409, "Run is busy; wait until it finishes.")
    try:
        result = pipeline.link_connection(run_id, key, body.credential_id)
    except KeyError:
        fail(404, "Connection form not found")
    except ValueError as exc:
        fail(400, str(exc))
    _audit(request, "connection_link" if body.credential_id else "connection_unlink", target=f"run:{run_id}",
           detail={"form": key, "credential": body.credential_id, "cases_added": len(result["added_cases"])})
    return result


@app.patch("/api/runs/{run_id}/test-cases/{case_id}")
def update_case(run_id: int, case_id: str, body: CaseUpdate, request: Request):
    run = _run_or_404(run_id)
    if run["busy"]:
        fail(409, "Run is busy; wait until it finishes.")
    case = next((c for c in store.get_test_cases(run_id) if c.id == case_id), None)
    if not case:
        fail(404, "Test case not found")
    changes = body.model_dump(exclude_none=True)
    edited = TestCase.model_validate({**case.model_dump(), **changes})
    normalized = normalize(edited, edited.screen_id)
    edited = edited.model_copy(update={"steps": normalized.steps, "title": normalized.title})
    screens = store.get_screens(run_id)
    issues = review_issues(edited, screens)
    if issues:
        fail(422, "The edited test case failed validation.", {"issues": issues})
    edited.requires_writes = requires_writes(edited, screens)
    edited = enrich(edited, screens)
    store.upsert_test_case(run_id, edited)
    _audit(request, "case_update", target=f"run:{run_id}/{case_id}", detail={"fields": sorted(changes)})
    return edited.model_dump()


@app.post("/api/runs/{run_id}/test-cases/status")
def bulk_status(run_id: int, body: BulkStatus, request: Request):
    run = _run_or_404(run_id)
    if run["busy"]:
        fail(409, "Run is busy; wait until it finishes.")
    wanted = None if body.ids is None else set(body.ids)
    chosen = [c for c in store.get_test_cases(run_id) if wanted is None or c.id in wanted]
    for case in chosen:
        case.status = body.status
    store.upsert_test_cases(run_id, chosen)  # one transaction for hundreds of cases
    changed = len(chosen)
    _audit(request, "case_status", target=f"run:{run_id}",
           detail={"status": body.status.value, "changed": changed})
    return {"changed": changed}


@app.post("/api/runs/{run_id}/execute", status_code=202)
def execute_run(run_id: int, request: Request):
    run = _run_or_404(run_id)
    try:
        pipeline.execute(run_id)
    except QueueFull as exc:
        fail(429, str(exc))
    except (RunBusy, RuntimeError) as exc:
        fail(409, str(exc))
    _audit(request, "run_execute", target=f"run:{run_id}")
    return _run_or_404(run_id)


@app.post("/api/runs/{run_id}/cancel", status_code=202)
def cancel_run(run_id: int, request: Request):
    """Cancel the run's queued or running stage. A running stage stops at its next checkpoint (within about
    a quarter of the job lease); its browser and test processes are killed."""
    _run_or_404(run_id)
    try:
        outcome = pipeline.cancel(run_id)
    except RuntimeError as exc:
        fail(409, str(exc))
    _audit(request, "run_cancel", target=f"run:{run_id}", detail={"outcome": outcome})
    return {"outcome": outcome, "run": _run_or_404(run_id)}


@app.get("/api/runs/{run_id}/jobs")
def run_jobs(run_id: int):
    _run_or_404(run_id)
    return pipeline.queue.history(run_id)


@app.get("/api/queue")
def queue_stats():
    worker = getattr(app.state, "worker", None)
    return {**pipeline.queue.stats(), "embedded_worker": bool(worker),
            "embedded_worker_busy": worker.busy() if worker else 0}


@app.get("/api/runs/{run_id}/script", response_class=PlainTextResponse)
def get_script(run_id: int):
    _run_or_404(run_id)
    path = pipeline.run_dir(run_id) / "tests" / "test_generated.py"
    if not path.exists():
        fail(404, "Scripts are generated when the run is executed.")
    return path.read_text()


@app.get("/api/runs/{run_id}/log", response_class=PlainTextResponse)
def get_log(run_id: int):
    _run_or_404(run_id)
    path = pipeline.run_dir(run_id) / "tests" / "pytest_output.txt"
    return path.read_text() if path.exists() else ""


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@app.get("/api/runs/{run_id}/export.xlsx")
def export_cases(run_id: int):
    """The run's test cases in the QA team's sheet layout (Test Scenarios | Screen Name | Priority)."""
    _run_or_404(run_id)
    data = sheets.export_workbook(store.get_test_cases(run_id), store.get_results(run_id))
    return Response(data, media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="autotest-run-{run_id}-test-cases.xlsx"'})


async def _scored(run_id: int, request: Request) -> sheets.Score:
    """Score the run against an official sheet sent as the raw request body. The sheet is the answer key:
    read in memory, never stored, never used for generation and never sent to Gemini."""
    _run_or_404(run_id)
    data = await request.body()
    if not data:
        fail(422, "Send the .xlsx file as the request body.")
    try:
        found = sheets.scenarios(sheets.read_sheet(data))
    except sheets.SheetError as exc:
        fail(422, str(exc))
    if not found:
        fail(422, "No scenarios found. The sheet needs a header such as 'Test Scenarios' in its first rows.")
    cases = [c for c in store.get_test_cases(run_id) if c.status != ReviewStatus.REJECTED]
    _audit(request, "sheet_score", target=f"run:{run_id}", detail={"scenarios": len(found)})  # counts only
    return sheets.score(cases, found)


@app.post("/api/runs/{run_id}/score")
async def score_against_sheet(run_id: int, request: Request):
    result = await _scored(run_id, request)
    return {"summary": result.summary(),
            "matched": [{"row": sc.row, "scenario": sc.text, "screen": sc.screen, "priority": sc.priority,
                         "case_id": c.id, "case": c.title, "overlap": sim} for sc, c, sim in result.matched],
            "missed": [{"row": sc.row, "scenario": sc.text, "screen": sc.screen, "priority": sc.priority}
                       for sc in result.missed]}


@app.post("/api/runs/{run_id}/score.xlsx")
async def score_report(run_id: int, request: Request):
    result = await _scored(run_id, request)
    return Response(sheets.score_workbook(result), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="autotest-run-{run_id}-vs-official-sheet.xlsx"'})


@app.get("/api/runs/{run_id}/report")
def get_report(run_id: int):
    _run_or_404(run_id)
    if not (pipeline.run_dir(run_id) / "report.html").exists():
        fail(404, "Report not generated yet.")
    return RedirectResponse(f"/files/runs/{run_id}/report.html")


@app.get("/files/runs/{run_id}/{rel:path}")
def run_file(run_id: int, rel: str):
    """Run artifacts (report, screenshots, traces). Only files inside the run's own directory are served."""
    _run_or_404(run_id)
    base = (RUNS_DIR / str(run_id)).resolve()
    path = (base / rel).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        fail(404, "File not found")
    csp = CSP_REPORT if path == base / "report.html" else CSP_ARTIFACT
    return FileResponse(path, headers={"Content-Security-Policy": csp})


# ---- saved credentials (secret values are never returned, logged or audited) ----------------------
def _credential_or_404(credential_id: str) -> dict:
    meta = credentials.get(credential_id)
    if not meta:
        fail(404, "Credential not found")
    return meta


@app.get("/api/credentials")
def list_credentials():
    return credentials.list()


@app.post("/api/credentials", status_code=201)
def create_credential(body: NewCredential, request: Request):
    try:
        meta = credentials.create(body.name, body.purpose, [f.model_dump() for f in body.fields],
                                  login_url=body.login_url, authorized=body.authorized)
    except (UnsafeTargetError, CredentialError) as exc:
        fail(400, str(exc))
    _audit(request, "credential_create", target=f"credential:{meta['id']}",
           detail={"purpose": meta["purpose"], "fields": len(meta["fields"])})
    return meta


@app.put("/api/credentials/{credential_id}")
def update_credential(credential_id: str, body: CredentialUpdate, request: Request):
    _credential_or_404(credential_id)
    try:
        meta = credentials.update(credential_id, [f.model_dump() for f in body.fields], name=body.name)
    except CredentialError as exc:
        fail(400, str(exc))
    _audit(request, "credential_update", target=f"credential:{credential_id}",
           detail={"fields": len(meta["fields"])})
    return meta


@app.delete("/api/credentials/{credential_id}")
def delete_credential(credential_id: str, request: Request):
    _credential_or_404(credential_id)
    credentials.delete(credential_id)
    _audit(request, "credential_delete", target=f"credential:{credential_id}")
    return {"ok": True}


@app.post("/api/credentials/{credential_id}/sign-in", status_code=201)
def sign_in_with_credential(credential_id: str, request: Request):
    """Sign in headlessly with a saved login; the result is a login session runs can use."""
    _credential_or_404(credential_id)
    try:
        meta = sessions.start_auto(credential_id)
    except SessionError as exc:
        fail(400, str(exc))
    _audit(request, "session_auto_sign_in", target=f"session:{meta['id']}", detail={"credential": credential_id})
    return meta


# ---- authenticated login sessions (metadata only: cookies/tokens are never returned) ----------------
def _session_or_404(session_id: str) -> dict:
    meta = sessions.get(session_id)
    if not meta:
        fail(404, "Session not found")
    return meta


@app.get("/api/sessions")
def list_sessions():
    return sessions.list()


@app.post("/api/sessions", status_code=201)
def start_session(body: NewSession, request: Request):
    """Open a visible browser on the backend machine for a manual login (OTP/MFA welcome)."""
    try:
        meta = sessions.start(body.name, body.login_url, body.authorized)
    except (UnsafeTargetError, SessionError) as exc:
        fail(400, str(exc))
    _audit(request, "session_start", target=f"session:{meta['id']}")
    return meta


@app.post("/api/sessions/{session_id}/save")
def save_session(session_id: str, request: Request):
    _session_or_404(session_id)
    try:
        sessions.finish(session_id)
    except SessionError as exc:
        fail(409, str(exc))
    _audit(request, "session_save", target=f"session:{session_id}")
    return {"ok": True}


@app.post("/api/sessions/{session_id}/cancel")
def cancel_session(session_id: str, request: Request):
    _session_or_404(session_id)
    try:
        sessions.cancel(session_id)
    except SessionError as exc:
        fail(409, str(exc))
    _audit(request, "session_cancel", target=f"session:{session_id}")
    return {"ok": True}


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, request: Request):
    _session_or_404(session_id)
    sessions.delete(session_id)
    _audit(request, "session_delete", target=f"session:{session_id}")
    return {"ok": True}


# ---- the dashboard itself (server deployment) ------------------------------------------------------
# On a server, build the UI once (npm run build) and let the API serve it: one port, so the client-address
# check above covers the dashboard too. (The Vite dev server proxies as 127.0.0.1 and is for this machine only.)
UI_DIST = Path(os.getenv("AUTOTEST_UI_DIST", str(Path(__file__).resolve().parents[2] / "frontend" / "dist")))
if os.getenv("AUTOTEST_SERVE_UI", "1") != "0" and (UI_DIST / "index.html").is_file():
    app.mount("/", StaticFiles(directory=UI_DIST, html=True), name="ui")
