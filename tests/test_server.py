"""Offline API tests: the Gemini client is faked and AI_Brain lives in tmp_path."""
import pytest
from fastapi.testclient import TestClient

import server
import yt_brief
from test_yt_brief import URL, VID, ApiError, FakeClient, reply

BASE = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def brain(tmp_path, monkeypatch):
    monkeypatch.setattr(yt_brief, "load_env", lambda: None)
    monkeypatch.setattr(yt_brief.time, "sleep", lambda seconds: None)
    for name in ("GEMINI_MODEL", "GEMINI_FALLBACK_MODELS", "BRIDGEHUB_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-KEY-123")
    monkeypatch.setenv("AI_BRAIN_DIR", str(tmp_path / "brain"))
    return tmp_path / "brain"


def web(client=None, stop=None, origin=BASE, peer="127.0.0.1", base=BASE):
    app = server.create_app(8765, client=client or FakeClient(), stop=stop)
    headers = {"Origin": origin} if origin else {}
    return TestClient(app, base_url=base, headers=headers, client=(peer, 50000))


def save(brain, text, name=VID):
    (brain / "notes").mkdir(parents=True, exist_ok=True)
    (brain / "notes" / f"{name}.md").write_text(text, encoding="utf-8")


def test_health_hides_secrets():
    response = web().get("/api/health")
    assert response.json()["key_configured"] is True
    assert response.json()["defaults"]["res"] == "low"
    assert "SECRET" not in response.text


def test_errors_are_redacted():
    fake = FakeClient(ApiError(400, "bad key SECRET-KEY-123"))
    response = web(fake).post("/api/brief", json={"url": URL})
    assert response.status_code == 502
    assert "SECRET" not in response.text and "***" in response.text


def test_private_is_refused(brain):
    fake = FakeClient()
    response = web(fake).post("/api/brief", json={"url": URL, "private": True})
    assert response.status_code == 403 and response.json()["kind"] == "private"
    assert fake.calls == [] and not brain.exists()


def test_cache_hit_and_confirmed_force():
    fake = FakeClient(reply(), reply("## 1. Goal\nNEW"))
    api = web(fake)
    first = api.post("/api/brief", json={"url": URL}).json()
    assert first["cached"] is False and first["total_tokens"] == 1000 and first["res"] == "low"
    assert api.post("/api/brief", json={"url": URL}).json()["cached"] is True
    assert len(fake.calls) == 1

    refused = api.post("/api/brief", json={"url": URL, "force": True})
    assert refused.status_code == 409 and refused.json()["kind"] == "confirm_overwrite"
    assert len(fake.calls) == 1
    forced = api.post("/api/brief", json={"url": URL, "force": True, "confirm_overwrite": True})
    assert "NEW" in forced.json()["html"] and len(fake.calls) == 2


@pytest.mark.parametrize("error, status, kind", [
    (ApiError(429, "quota_exceeded"), 429, "daily_quota"),
    (ApiError(429, "rate_limit_exceeded"), 429, "rate_limit"),
    (ApiError(503), 503, "overloaded"),
])
def test_quota_errors_are_distinct(error, status, kind, monkeypatch):
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "")
    monkeypatch.setattr(yt_brief, "RETRY_DELAYS", ())
    response = web(FakeClient(error)).post("/api/brief", json={"url": URL})
    assert (response.status_code, response.json()["kind"]) == (status, kind)


def test_bad_input_is_rejected():
    assert web().post("/api/brief", json={"url": "https://vimeo.com/1"}).status_code == 400
    assert web().post("/api/brief", json={"url": URL, "res": "ultra"}).status_code == 422


@pytest.mark.parametrize("bad", [
    "..%2F..%2Fmemory", "%2e%2e%2fmemory", "..%5Cmemory", "%2e%2e", "../memory",
    "short", "a" * 12, "aaaaaaaaaaa.partial",
])
def test_note_id_blocks_traversal(bad, brain):
    save(brain, "x")
    (brain / "memory.md").write_text("PRIVATE-MEMORY", encoding="utf-8")
    response = web().get(f"/api/notes/{bad}")
    assert response.status_code in (400, 404)
    assert "PRIVATE-MEMORY" not in response.text


def test_untrusted_html_is_escaped(brain):
    attack = ("## <script>alert(1)</script>\n- <img src=x onerror=alert(2)>\n> <iframe>\n"
              "`<svg onload=alert(3)>` **<b>** [x](javascript:alert(4))\n```\n</code></pre><script>\n```\n")
    save(brain, attack)
    html = web().get(f"/api/notes/{VID}").json()["html"]
    for tag in ("<script", "<img", "<iframe", "<svg", "<b>", "<a "):
        assert tag not in html
    assert "&lt;script&gt;" in html and "&lt;img src=x onerror=alert(2)&gt;" in html


def test_library_and_skills(brain):
    api = web(FakeClient(reply()))
    api.post("/api/brief", json={"url": URL})
    save(brain, "partial", name=f"{VID}.partial")
    [note] = api.get("/api/notes").json()
    assert note["video_id"] == VID and note["model"] == "gemini-helium"
    assert note["total_tokens"] == 1000 and note["goal"].startswith("Робот")
    assert api.get("/api/skills").json() == ["youtube-brief"]


def test_shutdown_from_own_page():
    stopped = []
    assert web(stop=lambda: stopped.append(1)).post("/api/shutdown").status_code == 200
    assert stopped == [1]


@pytest.mark.parametrize("options", [
    {"origin": "https://evil.example"},
    {"origin": None},
    {"origin": "null"},
    {"peer": "192.168.1.20"},
    {"base": "http://evil.example:8765"},
])
def test_shutdown_refused(options):
    stopped = []
    assert web(stop=lambda: stopped.append(1), **options).post("/api/shutdown").status_code == 403
    assert stopped == []


def test_cross_origin_read_is_refused():
    response = web(origin="https://evil.example").get("/api/notes")
    assert response.status_code == 403
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("path", [
    "/", "/app.js", "/style.css", "/manifest.json", "/icon-192.png", "/icon-512.png", "/icon.ico",
])
def test_static_assets(path):
    response = web(origin=None).get(path)
    assert response.status_code == 200
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_listens_on_loopback_only():
    assert server.HOST == "127.0.0.1"
