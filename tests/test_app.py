"""The HTTP guard: cross-site requests refused, the token enforced."""

import pytest
from fastapi.testclient import TestClient

from amadeus_amth import app as app_module


@pytest.fixture
def client(workspace):
    # Not entered as a context manager, so the lifespan (agent, heartbeat)
    # doesn't start: these routes don't need it.
    return TestClient(app_module.app)


def test_cross_site_post_is_refused(client):
    r = client.post("/feedback", json={"rating": "up", "text": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_same_origin_post_is_allowed(client):
    r = client.post("/feedback", json={"rating": "up", "text": "x"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200


def test_token_required_when_set(client, monkeypatch):
    monkeypatch.setattr(app_module, "TOKEN", "s3cret")
    assert client.get("/health").status_code == 200  # always open
    assert client.get("/history/days").status_code == 401
    assert client.get("/", headers={"Accept": "text/html"}, follow_redirects=False).headers["location"] == "/login"
    ok = client.get("/history/days", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200


def test_login_sets_a_cookie(client, monkeypatch):
    monkeypatch.setattr(app_module, "TOKEN", "s3cret")
    monkeypatch.setattr(app_module.asyncio, "sleep", _no_sleep)
    bad = client.post("/login", content="token=wrong", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert bad.status_code == 401
    good = client.post("/login", content="token=s3cret", follow_redirects=False,
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert good.status_code == 303 and app_module.COOKIE in good.cookies
    assert client.get("/history/days").status_code == 200  # the cookie now does it


async def _no_sleep(_):
    return None


def test_history_rejects_bad_days(client):
    assert client.get("/history?day=../../etc").status_code == 400
