"""Offline tests for background jobs: create, poll, resume, give up and clean up."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import server
import yt_brief
from test_yt_brief import TEXT, URL, VID, ApiError, reply


class APITimeoutError(Exception):
    """Same class name as the SDK error."""


def job(status="in_progress", errors=None):
    interaction = reply(status=status, text=TEXT if status != "in_progress" else "")
    interaction.id, interaction.errors = "int-1", errors
    return interaction


class Jobs:
    """Fake client: `gets` are returned in order, the last one repeats."""

    def __init__(self, *gets, create=None, delete_error=None):
        self.gets, self.created, self.delete_error = list(gets), create or job(), delete_error
        self.log, self.requests, self.note_saved_at_delete = [], [], None
        self.interactions = self

    def create(self, **kwargs):
        self.log.append("create")
        self.requests.append(kwargs)
        return self.created

    def get(self, job_id):
        self.log.append("get")
        outcome = self.gets.pop(0) if len(self.gets) > 1 else self.gets[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def cancel(self, job_id):
        self.log.append(f"cancel {job_id}")

    def delete(self, job_id):
        self.log.append(f"delete {job_id}")
        if self.on_delete:
            self.note_saved_at_delete = self.on_delete()
        if self.delete_error:
            raise self.delete_error

    on_delete = None


@pytest.fixture(autouse=True)
def brain(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(yt_brief, "clock", lambda: now[0])
    monkeypatch.setattr(yt_brief, "load_env", lambda: None)
    for name in ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FALLBACK_MODELS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AI_BRAIN_DIR", str(tmp_path / "brain"))
    brain.now = now
    return tmp_path / "brain"


def run(client, *args):
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        brain.now[0] += seconds

    return yt_brief.main([URL, *args], client=client, sleep=sleep), sleeps


def files(brain):
    note = brain / "notes" / f"{VID}.md"
    return note, note.with_suffix(".pending.json")


def leave_pending(brain, **extra):
    """Start a job and give up immediately, as an interrupted run would."""
    client = Jobs(job(), **extra)
    assert run(client, "--max-wait", "1")[0] == 4
    return client


def test_create_poll_save_delete(brain):
    note, pending = files(brain)
    seen = {}
    client = Jobs(job(), job("completed"))
    original_get = client.get

    def get(job_id):
        seen.update(json.loads(pending.read_text(encoding="utf-8")))
        return original_get(job_id)

    client.get = get
    client.on_delete = note.exists
    code, sleeps = run(client)

    assert code == 0 and sleeps == [10, 10]
    assert client.log == ["create", "get", "get", "delete int-1"]
    assert client.requests[0]["background"] is True and client.requests[0]["store"] is True
    assert "stream" not in client.requests[0]
    assert {"video_id", "interaction_id", "model", "res", "mode", "started_at"} <= set(seen)
    assert client.note_saved_at_delete is True
    assert "LM2596S-ADJ" in note.read_text(encoding="utf-8") and not pending.exists()


def test_delete_failure_still_succeeds(brain):
    client = Jobs(job("completed"), delete_error=ApiError(500))
    assert run(client)[0] == 0 and files(brain)[0].exists()


def test_resume_never_creates_again(brain, capsys):
    note, pending = files(brain)
    leave_pending(brain)
    client = Jobs(job("completed"))
    code, sleeps = run(client, "--res", "high")  # the job's own settings win
    assert code == 0 and sleeps == []
    assert client.log == ["get", "delete int-1"]
    assert "res=low" in note.read_text(encoding="utf-8") and not pending.exists()
    assert "no new request" in capsys.readouterr().err


def test_max_wait_keeps_pending(brain, capsys):
    client = Jobs(job())
    code, sleeps = run(client, "--max-wait", "25")
    assert code == 4 and sleeps == [10, 10, 5]
    assert files(brain)[1].exists() and not files(brain)[0].exists()
    assert "resume" in capsys.readouterr().err
    assert not any(entry.startswith(("delete", "cancel")) for entry in client.log)


@pytest.mark.parametrize("status, errors, code", [
    ("failed", None, 1),
    ("cancelled", None, 1),
    ("failed", [{"code": "quota_exceeded"}], 3),
])
def test_failed_job_is_cleaned_up(brain, status, errors, code):
    client = Jobs(job(status, errors))
    assert run(client)[0] == code
    assert not files(brain)[0].exists() and not files(brain)[1].exists()
    assert client.log[-1] == "delete int-1"


def test_incomplete_job_keeps_partial(brain):
    assert run(Jobs(job("incomplete")))[0] == 1
    note, pending = files(brain)
    assert note.with_suffix(".partial.md").exists() and not note.exists() and not pending.exists()


@pytest.mark.parametrize("error", [APITimeoutError("t"), ApiError(503), ApiError(429, "quota_exceeded")])
def test_poll_errors_are_retried_without_recreating(brain, error):
    client = Jobs(error, error, job("completed"))
    assert run(client)[0] == 0
    assert client.log == ["create", "get", "get", "get", "delete int-1"]


def test_unexpected_poll_error_keeps_the_job(brain):
    assert run(Jobs(ApiError(403)))[0] == 1
    assert files(brain)[1].exists()


def test_expired_job_is_forgotten_without_spending_quota(brain):
    leave_pending(brain)
    client = Jobs(ApiError(404))
    assert run(client)[0] == 1
    assert client.log == ["get"] and not files(brain)[1].exists()


def test_force_replaces_the_job(brain):
    leave_pending(brain)
    client = Jobs(job("completed"))
    assert run(client, "--force")[0] == 0
    assert client.log[:3] == ["cancel int-1", "delete int-1", "create"]


def test_damaged_pending_file_never_spends_quota(brain):
    pending = files(brain)[1]
    pending.parent.mkdir(parents=True)
    pending.write_text("{broken", encoding="utf-8")
    client = Jobs(job("completed"))
    assert run(client)[0] == 1 and client.log == []


def test_sync_is_not_stored(brain):
    client = Jobs(create=reply())
    assert run(client, "--sync")[0] == 0
    request = client.requests[0]
    assert request["store"] is False and "background" not in request and request["timeout"] == 1800
    assert client.log == ["create"]


def test_private_still_refuses(brain):
    client = Jobs()
    assert run(client, "--private")[0] == 2
    assert client.log == [] and not brain.exists()


def test_web_returns_pending_then_resumes(brain, monkeypatch):
    monkeypatch.setattr(server, "POLL_WINDOW", 0)
    client = Jobs(job("completed"))
    base = "http://127.0.0.1:8765"
    api = TestClient(server.create_app(8765, client=client), base_url=base, headers={"Origin": base})

    first = api.post("/api/brief", json={"url": URL})
    assert first.status_code == 202 and first.json() == {"kind": "pending"}
    assert api.post("/api/brief", json={"url": URL, "force": True}).status_code == 409
    monkeypatch.setattr(server, "POLL_WINDOW", 20)
    done = api.post("/api/brief", json={"url": URL})
    assert done.status_code == 200 and done.json()["cached"] is False
    assert client.log == ["create", "get", "delete int-1"]


def test_real_sdk_background_round_trip(brain, monkeypatch):
    """The installed SDK against a localhost server: paths, body and parsed result."""
    monkeypatch.setattr(yt_brief, "POLL_SECONDS", 0)
    seen = SimpleNamespace(calls=[], body=None, polls=0)
    done = {
        "id": "int-9", "status": "completed",
        "created": "2026-12-29T00:00:00Z", "updated": "2026-12-29T00:00:00Z",
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": TEXT}]}],
        "usage": {"total_input_tokens": 9, "total_output_tokens": 1, "total_tokens": 10},
    }

    class Handler(BaseHTTPRequestHandler):
        def answer(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            seen.calls.append("POST")
            seen.body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.answer(200, {**done, "status": "in_progress", "steps": []})

        def do_GET(self):
            seen.calls.append("GET")
            seen.polls += 1
            if seen.polls == 1:
                self.answer(503, {"error": {"code": "service_unavailable", "message": "x"}})
            else:
                self.answer(200, done)

        def do_DELETE(self):
            seen.calls.append("DELETE " + self.path.rsplit("/", 1)[-1])
            self.answer(200, {})

        def log_message(self, *args):
            pass

    fake = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    try:
        client = yt_brief.make_client("dummy", f"http://127.0.0.1:{fake.server_port}")
        result = yt_brief.brief(URL, mode="auto", client=client, sleep=lambda s: None)
    finally:
        fake.shutdown()
    assert seen.calls == ["POST", "GET", "GET", "DELETE int-9"]
    assert seen.body["background"] is True and seen.body["store"] is True
    assert seen.body["input"][0]["content"][0]["processing"] == "auto"
    assert "LM2596S-ADJ" in result.note and "tokens=10" in result.note
