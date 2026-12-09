"""Monitoring: one status document for the dashboard's Monitoring page, and alerts.

Checks: database and migrations, disk space, backups (age of the newest good one, last attempt), the scheduler
heartbeat, the job queue (stuck jobs), scheduled runs (last outcome, newly failing tests, overdue slots),
recent runs, whether each scheduled target answers on its port (a TCP connect only: no request is sent, so
nothing is logged on the target), and whether Gemini is configured.

Alerts are derived from those checks every time; nothing is stored except which alerts were last sent.
With ``AUTOTEST_ALERT_WEBHOOK`` set (an https URL, e.g. a Teams or Slack incoming webhook), each new alert is
posted there once as JSON ``{"text": ...}``; alert texts carry no passwords, cookies or tokens.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import backup, migrations

log = logging.getLogger("autotest.monitor")
BACKUP_MAX_AGE_H = 26
QUEUE_STUCK_MIN = 30
_REACH_CACHE: dict[str, tuple[float, dict]] = {}
_SIZE_CACHE: dict[str, tuple[float, int]] = {}


def _age_h(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return (datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds() / 3600
    except ValueError:
        return None


def _dir_bytes(path: Path) -> int:
    hit = _SIZE_CACHE.get(str(path))
    if hit and time.monotonic() - hit[0] < 300:
        return hit[1]
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    _SIZE_CACHE[str(path)] = (time.monotonic(), total)
    return total


def reachable(origin: str, timeout: float = 3.0) -> dict:
    """TCP connect to the target's host and port (cached for a minute)."""
    hit = _REACH_CACHE.get(origin)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    parts = urlsplit(origin)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    started = time.monotonic()
    try:
        with socket.create_connection((parts.hostname, port), timeout=timeout):
            out = {"ok": True, "ms": round((time.monotonic() - started) * 1000)}
    except OSError as exc:
        out = {"ok": False, "error": type(exc).__name__}
    _REACH_CACHE[origin] = (time.monotonic(), out)
    return out


def status(*, store, schedules, queue, data_dir: Path, db_path: Path, gemini_configured: bool,
           scheduler_on: bool, check_targets: bool = True) -> dict:
    alerts: list[dict] = []

    def alert(level: str, key: str, message: str) -> None:
        alerts.append({"level": level, "key": key, "message": message})

    # database
    try:
        store.ping()
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
        alert("critical", "database", "The database cannot be read.")
    version = migrations.current_version(db_path)
    if version != migrations.LATEST:
        alert("critical", "migrations", f"Database schema is at version {version}, expected {migrations.LATEST}.")

    # disk
    usage = shutil.disk_usage(data_dir)
    free_gb = usage.free / 1024 ** 3
    if free_gb < 1:
        alert("critical", "disk", f"Only {free_gb:.1f} GB free on the data disk.")
    elif free_gb < 5:
        alert("warning", "disk", f"{free_gb:.1f} GB free on the data disk.")

    # backups
    backups = backup.list_backups(data_dir)
    good = next((b for b in backups if b.get("ok")), None)
    good_age = _age_h(good["created_at"]) if good else None
    last_result = schedules.state("backup_last_result")
    backups_on = os.environ.get("AUTOTEST_BACKUPS", "1") != "0"
    if backups_on and (good is None or good_age > BACKUP_MAX_AGE_H):
        alert("warning", "backup_stale", "No good backup in the last {} h.".format(BACKUP_MAX_AGE_H)
              if good else "There is no good backup yet.")
    if last_result and not last_result.get("ok"):
        alert("critical", "backup_failed", "The last backup failed: "
              + (last_result.get("error") or f"integrity check of {last_result.get('name')} failed"))

    # scheduler
    beat = schedules.state("scheduler_heartbeat")
    beat_age_min = (_age_h(beat) or 0) * 60 if beat else None
    if scheduler_on and (beat_age_min is None or beat_age_min > 5):
        alert("critical", "scheduler", "The scheduler has not run for {} minutes.".format(round(beat_age_min))
              if beat_age_min is not None else "The scheduler has not started.")

    # queue
    q = queue.stats()
    oldest = queue.oldest_queued_age_s() if hasattr(queue, "oldest_queued_age_s") else None
    if oldest is not None and oldest > QUEUE_STUCK_MIN * 60 and q["running"] == 0:
        alert("critical", "queue_stuck", f"A job has waited {round(oldest / 60)} min and nothing is running "
                                         "(is the worker running?).")

    # schedules and their targets
    items = []
    origins: dict[str, list[str]] = {}
    for sch in schedules.list():
        out = sch.get("last_outcome") or {}
        url = sch["config"].get("url")
        if not url and sch["kind"] == "rerun":
            base = store.get_run(int(sch["config"]["run_id"]))
            url = base["url"] if base else None
        if url and sch["enabled"]:
            o = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
            origins.setdefault(o, []).append(sch["name"])
        overdue = sch["enabled"] and not sch["pending"] and sch.get("next_run_at") \
            and (_age_h(sch["next_run_at"]) or 0) > 1
        items.append({"id": sch["id"], "name": sch["name"], "kind": sch["kind"], "enabled": sch["enabled"],
                      "when": sch["when"], "next_run_at": sch["next_run_at"], "running": bool(sch["pending"]),
                      "last": out, "overdue": bool(overdue)})
        if not sch["enabled"]:
            continue
        if out.get("status") == "error":
            alert("critical", f"schedule_{sch['id']}_error", f"Schedule '{sch['name']}': {out.get('message')}")
        elif out.get("new_failures"):
            alert("warning", f"schedule_{sch['id']}_regress_{out.get('run_id')}",
                  f"Schedule '{sch['name']}': {len(out['new_failures'])} test(s) passed before and fail now "
                  f"(run {out.get('run_id')}: {', '.join(out['new_failures'][:8])}).")
        if overdue:
            alert("warning", f"schedule_{sch['id']}_overdue", f"Schedule '{sch['name']}' is overdue.")
    targets = []
    if check_targets:
        for o, names in origins.items():
            r = reachable(o)
            targets.append({"origin": o, "schedules": names, **r})
            if not r["ok"]:
                alert("critical", f"target_{o}", f"{o} does not answer ({r.get('error')}); scheduled runs of "
                                                 f"{', '.join(names)} will fail (VPN connected?).")

    # recent runs
    recent = []
    for run in store.list_runs(limit=15):
        s = run.get("summary") or {}
        recent.append({"id": run["id"], "stage": run["stage"], "url": run["url"], "created_at": run["created_at"],
                       "total": s.get("total"), "passed": s.get("passed"),
                       "failed": (s.get("failed") or 0) + (s.get("error") or 0) if s.get("total") else None,
                       "blocked": s.get("blocked"), "flaky": s.get("flaky"),
                       "scheduled": bool((run.get("options") or {}).get("rerun_of")
                                         or (run.get("options") or {}).get("approved_by_schedule"))})
    if not gemini_configured:
        alert("info", "gemini", "Gemini is not configured: runs use the rule-based generator only.")

    order = {"critical": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda a: order[a["level"]])
    return {
        "ok": not any(a["level"] == "critical" for a in alerts), "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "alerts": alerts,
        "database": {"ok": db_ok, "schema_version": version, "bytes": db_path.stat().st_size if db_path.exists() else 0},
        "disk": {"free_gb": round(free_gb, 1), "data_bytes": _dir_bytes(data_dir)},
        "backups": {"enabled": backups_on, "count": len(backups), "latest_good": good,
                    "latest_good_age_h": round(good_age, 1) if good_age is not None else None,
                    "last_attempt": last_result, "keep": backup.keep(),
                    "time": os.environ.get("AUTOTEST_BACKUP_TIME", "02:30"), "items": backups[:20]},
        "scheduler": {"enabled": scheduler_on, "heartbeat": beat,
                      "heartbeat_age_min": round(beat_age_min, 1) if beat_age_min is not None else None},
        "queue": {**q, "oldest_queued_age_s": oldest},
        "schedules": items, "targets": targets, "recent_runs": recent,
        "gemini_configured": gemini_configured,
    }


def notify(alerts: list[dict], schedules) -> list[str]:
    """Post each alert not sent before to AUTOTEST_ALERT_WEBHOOK (once per alert key). Returns keys sent."""
    url = os.environ.get("AUTOTEST_ALERT_WEBHOOK", "").strip()
    current = {a["key"] for a in alerts if a["level"] != "info"}
    sent_before = set(schedules.state("alerts_sent") or [])
    new = [a for a in alerts if a["key"] in current - sent_before]
    if not url or not url.startswith("https://"):
        schedules.set_state("alerts_sent", sorted(current & sent_before | current))
        return []
    sent = []
    for a in new:
        body = json.dumps({"text": f"AutoTest {a['level']}: {a['message']}"}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10):  # noqa: S310 - https only, operator-configured
                sent.append(a["key"])
        except OSError as exc:
            log.warning("alert webhook failed: %s", type(exc).__name__)
    # cleared alerts may be sent again if they come back; alerts that failed to send are retried next time
    schedules.set_state("alerts_sent", sorted((sent_before & current) | set(sent)))
    return sent
