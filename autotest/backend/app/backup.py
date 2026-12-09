"""Backups of AutoTest's own data: the SQLite database (runs, cases, results, schedules, saved credentials, all
as stored), the key that decrypts saved credentials and sessions, and optionally the run artifacts.

* ``create()``: SQLite's online backup API (consistent while the server runs), then ``PRAGMA integrity_check``
  on the copy; a backup that fails the check is kept but marked bad and never counted as the latest good one.
* Rotation: the newest ``AUTOTEST_BACKUP_KEEP`` (default 14) are kept.
* The key file is included unless ``AUTOTEST_BACKUP_INCLUDE_KEY=0``: without it a restored database cannot
  decrypt its saved credentials. With it, a backup is as sensitive as the data folder itself (0700/0600).
* ``AUTOTEST_BACKUP_RUNS=1`` adds data/runs (screenshots, reports, logs) as runs.tar.gz; off by default (large).
* Restore is a command, run with the server stopped::

      python -m app.backup list
      python -m app.backup create
      python -m app.backup restore data/backups/2026-12-10T02-30-00

  Before replacing anything, restore copies the current database and key to ``data/backups/pre-restore-…``.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path

from . import migrations

DB_NAME = "autotest.sqlite3"
KEY_NAME = "session.key"


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def keep() -> int:
    return _env_int("AUTOTEST_BACKUP_KEEP", 14)


def backup_dir(data_dir: Path) -> Path:
    path = Path(os.environ.get("AUTOTEST_BACKUP_DIR") or data_dir / "backups")
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def create(data_dir: Path, *, reason: str = "manual") -> dict:
    """Write one backup; its manifest (also saved as manifest.json inside it)."""
    started = time.monotonic()
    root = backup_dir(data_dir)
    stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    target = root / stamp
    n = 1
    while target.exists():
        n += 1
        target = root / f"{stamp}-{n}"
    target.mkdir(mode=0o700)
    db_copy = target / DB_NAME
    src = sqlite3.connect(data_dir / DB_NAME, timeout=30)
    dst = sqlite3.connect(db_copy)
    try:
        src.backup(dst)  # consistent snapshot while the server keeps writing
    finally:
        dst.close()
        src.close()
    os.chmod(db_copy, 0o600)
    check = sqlite3.connect(db_copy)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        runs = check.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        version = check.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] \
            if check.execute("SELECT name FROM sqlite_master WHERE name='schema_migrations'").fetchone() else None
    finally:
        check.close()
    key_file = data_dir / "sessions" / ".key"
    include_key = os.environ.get("AUTOTEST_BACKUP_INCLUDE_KEY", "1") != "0" and key_file.exists()
    if include_key:
        shutil.copyfile(key_file, target / KEY_NAME)
        os.chmod(target / KEY_NAME, 0o600)
    runs_archive = False
    if os.environ.get("AUTOTEST_BACKUP_RUNS") == "1" and (data_dir / "runs").exists():
        with tarfile.open(target / "runs.tar.gz", "w:gz") as tar:
            tar.add(data_dir / "runs", arcname="runs")
        os.chmod(target / "runs.tar.gz", 0o600)
        runs_archive = True
    manifest = {"name": target.name, "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "reason": reason, "ok": integrity == "ok", "integrity": integrity, "runs": runs,
                "schema_version": version, "db_bytes": db_copy.stat().st_size, "includes_key": include_key,
                "includes_runs": runs_archive, "seconds": round(time.monotonic() - started, 2)}
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2))
    prune(data_dir)
    return manifest


def list_backups(data_dir: Path) -> list[dict]:
    out = []
    root = backup_dir(data_dir)
    for path in sorted(root.iterdir(), reverse=True):
        man = path / "manifest.json"
        if not path.is_dir() or not man.exists() or path.name.startswith("pre-restore-"):
            continue
        try:
            out.append(json.loads(man.read_text()))
        except ValueError:
            out.append({"name": path.name, "ok": False, "integrity": "manifest unreadable"})
    return out


def latest_good(data_dir: Path) -> dict | None:
    return next((b for b in list_backups(data_dir) if b.get("ok")), None)


def prune(data_dir: Path) -> list[str]:
    """Keep the newest `keep()` backups (bad ones count too: they are evidence); delete the rest."""
    removed = []
    for b in list_backups(data_dir)[keep():]:
        shutil.rmtree(backup_dir(data_dir) / b["name"], ignore_errors=True)
        removed.append(b["name"])
    return removed


def restore(data_dir: Path, source: Path) -> dict:
    """Replace the database (and key, if the backup has one) with the backup's. Run with the server stopped."""
    source = Path(source)
    man = json.loads((source / "manifest.json").read_text())
    if not man.get("ok"):
        raise ValueError(f"Backup {source.name} failed its integrity check ({man.get('integrity')}); not restored.")
    check = sqlite3.connect(source / DB_NAME)
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"Backup {source.name} no longer passes the integrity check; not restored.")
    finally:
        check.close()
    safety = backup_dir(data_dir) / f"pre-restore-{datetime.now().strftime('%Y-%m-%dT%H-%M-%S')}"
    safety.mkdir(mode=0o700)
    live = data_dir / DB_NAME
    if live.exists():
        src, dst = sqlite3.connect(live, timeout=30), sqlite3.connect(safety / DB_NAME)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    key_file = data_dir / "sessions" / ".key"
    if key_file.exists():
        shutil.copyfile(key_file, safety / KEY_NAME)
    # SQLite's backup API writes the backup's pages into the live database (WAL and all), rather than
    # replacing files under SQLite, which can corrupt a WAL database
    src, dst = sqlite3.connect(source / DB_NAME), sqlite3.connect(live, timeout=30)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.chmod(live, 0o600)
    if (source / KEY_NAME).exists():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / KEY_NAME, key_file)
        os.chmod(key_file, 0o600)
    if (source / "runs.tar.gz").exists():
        with tarfile.open(source / "runs.tar.gz") as tar:
            tar.extractall(data_dir, filter="data")
    migrations.migrate(live)  # an older backup is brought up to the current schema
    return {"restored": source.name, "previous_saved_in": str(safety)}


def main(argv: list[str]) -> int:
    from .config import get_settings

    data_dir = get_settings().data_dir
    cmd = argv[0] if argv else "list"
    if cmd == "create":
        print(json.dumps(create(data_dir, reason="command"), indent=2))
    elif cmd == "list":
        for b in list_backups(data_dir):
            print(f"{b['name']}  {'ok ' if b.get('ok') else 'BAD'}  runs={b.get('runs')}  "
                  f"{(b.get('db_bytes') or 0) // 1024} KiB  key={'yes' if b.get('includes_key') else 'no'}")
    elif cmd == "restore" and len(argv) == 2:
        print("Stop the AutoTest server before restoring.")
        print(json.dumps(restore(data_dir, Path(argv[1])), indent=2))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
