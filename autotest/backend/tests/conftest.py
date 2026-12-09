import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

DEMO_DIR = BACKEND / "demo_site"
# FastAPI's TestClient sends "Host: testserver"; the API only answers allowlisted host names (DNS rebinding).
os.environ.setdefault("AUTOTEST_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,testserver")
# Machine-specific settings in autotest/.env (internal address, certificate exceptions) never reach the tests:
# an empty value is kept by load_dotenv(override=False).
for _local in ("AUTOTEST_ALLOWED_PRIVATE_NETS", "AUTOTEST_TLS_NAME_EXCEPTIONS", "AUTOTEST_CA_BUNDLE", "AUTOTEST_READ_POSTS",
               "AUTOTEST_ALERT_WEBHOOK"):
    os.environ.setdefault(_local, "")
# No background scheduler or daily backup inside the test process (tests that need them start them).
os.environ.setdefault("AUTOTEST_SCHEDULER", "0")
os.environ.setdefault("AUTOTEST_BACKUPS", "0")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def demo_url():
    """Serve the local DemoShop fixture (static pages + server-side cart) on a random loopback port."""
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(BACKEND / "demo_server.py"), str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/index.html"
    proc.terminate()
    proc.wait(timeout=5)


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOTEST_DATA_DIR", str(tmp_path))
    return tmp_path



@pytest.fixture()
def api(data_dir):
    """A fresh API app on an empty data dir, with its embedded worker running.
    Yields (TestClient, the reloaded app.main module); the worker is stopped afterwards."""
    import importlib

    from fastapi.testclient import TestClient

    import app.main as main
    importlib.reload(main)
    with TestClient(main.app, client=("127.0.0.1", 50000)) as client:  # runs the lifespan: starts and stops the embedded worker
        yield client, main
