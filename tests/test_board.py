"""Offline integration coverage with isolated database, applicant and transports."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.board as board
import app.discovery as discovery
from app.mail.sender import ProductionMailer
from contracts.models import Profile

API = "/api/discovery"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("USE_FAKES", "true")
    monkeypatch.setattr(board, "get_session_secret", lambda: "test-only-secret")
    mail = AsyncMock(side_effect=AssertionError("Mail transport must never run"))
    monkeypatch.setattr(ProductionMailer, "send_application", mail)
    base = dict(title="Junior Engineer", email="jobs@example.org",
                subject="Junior Engineer Application", method="email", description="Python")
    pintern = dict(base, url="https://pintern.net/job/paid-amazon-internship-at-shariq-enterprises/")
    pool = dict(base, url="https://internpools.com/post/example")
    batches = {
        "pintern": [pintern],
        "internpools": [pool, dict(pool, url=pool["url"] + "/?ref=test#main")],
    }
    monkeypatch.setattr(discovery, "discover", lambda source, limit: batches[source])
    app = FastAPI()
    app.include_router(board.board)
    app.dependency_overrides[board.require_auth] = lambda: "test-session"
    app.state.profile = Profile(name="Example", email="person@example.org", phone="0000",
                                location="Remote", links={"portfolio":"https://example.org/"})
    board.setup_board(app, None, None)
    with TestClient(app) as c:
        c.headers["X-CSRF-Token"] = c.get(API).json()["csrf_token"]
        yield c
    app.state.board_db.dispose()
    mail.assert_not_called()


def sync(client, source="internpools"):
    assert client.post(f"{API}/sync/{source}").status_code == 200
    return next(j for j in client.get(API).json()["jobs"] if j["source"] == source)


def test_sync_inbox_and_interview_protection(client):
    row = sync(client, "pintern")
    assert row["status"] == "interview"
    for action in ("prepare", "approve", "shortlist", "reject"):
        assert client.post(f"{API}/{row['id']}/{action}").status_code == 409
    sync(client)
    sync(client)
    data = client.get(API).json()
    assert len(data["jobs"]) == 2
    assert all("checked" in v for v in data["sources"].values())


def test_draft_cv_approval_no_dispatch(client):
    path = f"{API}/{sync(client)['id']}"
    assert client.post(path + "/approve").status_code == 409
    assert client.post(path + "/shortlist").json()["status"] == "shortlisted"
    assert client.post(path + "/prepare").json()["status"] == "prepared"
    draft = client.get(API).json()["jobs"][0]["draft"]
    assert "Subject: Junior Engineer Application" in draft
    assert "https://example.org/" in draft
    pdf = client.get(path + "/cv")
    assert pdf.content.startswith(b"%PDF-")
    assert pdf.headers["cache-control"] == "no-store"
    version=client.get(API).json()["jobs"][0]["version"]
    assert client.post(path + "/approve",json={"version":"old"}).status_code==409
    assert client.post(path + "/approve",json={"version":version}).json() == {"status":"approved","sent":False}
    assert client.post(path + "/approve").status_code == 409
    assert sync(client)["status"] == "approved"


def test_csrf_and_failure_recovery(client, monkeypatch):
    path = f"{API}/sync/internpools"
    assert client.post(path, headers={"X-CSRF-Token":"bad"}).status_code == 403
    assert client.get(API).json()["jobs"] == []
    job = sync(client)
    del client.headers["X-CSRF-Token"]
    assert client.post(f"{API}/{job['id']}/prepare").status_code == 403
    client.headers["X-CSRF-Token"] = client.get(API).json()["csrf_token"]

    def offline(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(discovery, "discover", offline)
    assert client.post(path).status_code == 502
    data = client.get(API).json()
    assert "retry" in data["sources"]["internpools"]
    assert data["jobs"] == [job]


def test_stale_approval_and_walkin(client, monkeypatch):
    job = sync(client)
    path = f"{API}/{job['id']}"
    assert client.post(path + "/prepare").is_success
    client.app.state.profile.name = "Updated"
    assert client.post(path + "/approve").status_code == 409
    monkeypatch.setattr(discovery, "discover", lambda source, limit: [dict(job, method="walk-in")])
    changed = sync(client)
    assert changed["status"] == "shortlisted"
    assert not changed["draft"]
    assert client.post(path + "/prepare").status_code == 409
