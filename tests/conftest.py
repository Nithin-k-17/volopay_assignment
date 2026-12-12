import os
import sys
import tempfile
from pathlib import Path

# Isolated database for every test run (must be set before the app is imported).
_tmp = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.as_posix()}"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:  # runs startup: creates tables + demo account
        yield c


@pytest.fixture()
def demo(client):
    client.post("/login", data={"email": "demo@dueflow.app", "password": "dueflow-demo"})
    yield client
    client.get("/logout")
