"""FastAPI application: REST API for the dashboard + static run artifacts."""

from __future__ import annotations

import logging
import os
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import get_settings
from .db import Store
from .models import Category, ReviewStatus, TestCase, TestStep
from .pipeline import Pipeline
from .safety import UnsafeTargetError
from .sessions import SessionError, SessionManager, SessionVault
from .steps import normalize, validate_case

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

settings = get_settings()
store = Store(settings.data_dir / "autotest.sqlite3")
sessions = SessionManager(settings.data_dir / "autotest.sqlite3", SessionVault(settings.data_dir / "sessions"),
                          headless=os.getenv("AUTOTEST_LOGIN_HEADLESS") == "1")
pipeline = Pipeline(settings, store, sessions)
store.fail_interrupted_runs()
sessions.recover_interrupted()
(settings.data_dir / "runs").mkdir(exist_ok=True)

app = FastAPI(title="AutoTest prototype", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])
app.mount("/files/runs", StaticFiles(directory=settings.data_dir / "runs"), name="runs")


class NewRun(BaseModel):
    url: str
    authorized: bool = False
    ai_mode: Literal["gemini", "heuristic"] = "heuristic"
    max_screens: int | None = Field(default=None, ge=1, le=50)
    session_id: str | None = None


class NewSession(BaseModel):
    name: str = ""
    login_url: str
    authorized: bool = False


class CaseUpdate(BaseModel):
    title: str | None = None
    priority: Literal["P", ""] | None = None
    category: Category | None = None
    expected_result: str | None = None
    status: ReviewStatus | None = None
    steps: list[TestStep] | None = None


class BulkStatus(BaseModel):
    status: ReviewStatus
    ids: list[str] | None = None  # None = all cases in the run


def _run_or_404(run_id: int) -> dict:
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    run["busy"] = pipeline.is_busy(run_id)
    return run


@app.get("/api/health")
def health():
    return {"ok": True, "gemini_configured": settings.gemini_configured, "gemini_model": settings.gemini_model,
            "max_screens": settings.max_screens}


@app.get("/api/runs")
def list_runs():
    return store.list_runs()


@app.post("/api/runs", status_code=201)
def create_run(body: NewRun):
    try:
        run_id = pipeline.start(body.url, body.authorized, body.ai_mode, body.max_screens,
                                session_id=body.session_id or None)
    except (UnsafeTargetError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return _run_or_404(run_id)


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    run = _run_or_404(run_id)
    run["screens"] = [s.model_dump(exclude={"aria_snapshot"}) for s in store.get_screens(run_id)]
    run["test_cases"] = [c.model_dump() for c in store.get_test_cases(run_id)]
    run["results"] = [r.model_dump() for r in store.get_results(run_id)]
    return run


@app.patch("/api/runs/{run_id}/test-cases/{case_id}")
def update_case(run_id: int, case_id: str, body: CaseUpdate):
    run = _run_or_404(run_id)
    if run["busy"]:
        raise HTTPException(409, "Run is busy; wait until it finishes.")
    case = next((c for c in store.get_test_cases(run_id) if c.id == case_id), None)
    if not case:
        raise HTTPException(404, "Test case not found")
    changes = body.model_dump(exclude_none=True)
    edited = TestCase.model_validate({**case.model_dump(), **changes})
    normalized = normalize(edited, edited.screen_id)
    edited = edited.model_copy(update={"steps": normalized.steps, "title": normalized.title})
    issues = validate_case(edited, store.get_screens(run_id))
    if issues:
        raise HTTPException(422, {"issues": issues})
    store.upsert_test_case(run_id, edited)
    return edited.model_dump()


@app.post("/api/runs/{run_id}/test-cases/status")
def bulk_status(run_id: int, body: BulkStatus):
    if _run_or_404(run_id)["busy"]:
        raise HTTPException(409, "Run is busy; wait until it finishes.")
    changed = 0
    for case in store.get_test_cases(run_id):
        if body.ids is None or case.id in body.ids:
            case.status = body.status
            store.upsert_test_case(run_id, case)
            changed += 1
    return {"changed": changed}


@app.post("/api/runs/{run_id}/execute", status_code=202)
def execute_run(run_id: int):
    _run_or_404(run_id)
    try:
        pipeline.execute(run_id)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _run_or_404(run_id)


@app.get("/api/runs/{run_id}/script", response_class=PlainTextResponse)
def get_script(run_id: int):
    path = pipeline.run_dir(run_id) / "tests" / "test_generated.py"
    if not path.exists():
        raise HTTPException(404, "Scripts are generated when the run is executed.")
    return path.read_text()


@app.get("/api/runs/{run_id}/log", response_class=PlainTextResponse)
def get_log(run_id: int):
    path = pipeline.run_dir(run_id) / "tests" / "pytest_output.txt"
    return path.read_text() if path.exists() else ""


@app.get("/api/runs/{run_id}/report")
def get_report(run_id: int):
    path = pipeline.run_dir(run_id) / "report.html"
    if not path.exists():
        raise HTTPException(404, "Report not generated yet.")
    return RedirectResponse(f"/files/runs/{run_id}/report.html")


# ---- authenticated sessions (metadata only: cookies/tokens are never returned) ------------
@app.get("/api/sessions")
def list_sessions():
    return sessions.list()


@app.post("/api/sessions", status_code=201)
def start_session(body: NewSession):
    """Open a visible browser on the backend machine for a manual login (OTP/MFA welcome)."""
    try:
        return sessions.start(body.name, body.login_url, body.authorized)
    except (UnsafeTargetError, SessionError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/sessions/{session_id}/save")
def save_session(session_id: str):
    try:
        sessions.finish(session_id)
    except SessionError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.post("/api/sessions/{session_id}/cancel")
def cancel_session(session_id: str):
    try:
        sessions.cancel(session_id)
    except SessionError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str):
    sessions.delete(session_id)
    return {"ok": True}
