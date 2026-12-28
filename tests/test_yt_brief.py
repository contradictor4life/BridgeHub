"""Offline tests: the API is faked and AI_Brain lives in tmp_path."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yt_brief  # noqa: E402

VID = "dQw4w9WgXcQ"
URL = f"https://youtu.be/{VID}"
TEXT = "## 1. Goal\nРобот с LM2596S-ADJ, 3.3 V, GPIO21\n\n## Claude handoff\nПрехвърляне"


class ApiError(Exception):
    def __init__(self, status, code=""):
        super().__init__(f"Error code: {status} {code}")
        self.status_code = status
        self.body = {"error": {"code": code}}


def reply(text=TEXT, total=1000, status="completed"):
    usage = SimpleNamespace(total_input_tokens=900, total_output_tokens=100,
                            total_thought_tokens=0, total_tokens=total)
    return SimpleNamespace(output_text=text, status=status, usage=usage)


class FakeClient:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes) or [reply()]
        self.calls = []
        self.interactions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def brain(tmp_path, monkeypatch):
    monkeypatch.setattr(yt_brief, "load_env", lambda: None)
    for name in ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FALLBACK_MODELS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AI_BRAIN_DIR", str(tmp_path / "brain"))
    return tmp_path / "brain"


def run(client, *args):
    delays = []
    code = yt_brief.main(list(args), client=client, sleep=delays.append)
    return code, delays


@pytest.mark.parametrize("url", [
    f"https://www.youtube.com/watch?v={VID}",
    f"https://youtube.com/watch?t=5&v={VID}&list=x",
    f"https://youtu.be/{VID}?si=abc",
    f"https://www.youtube.com/shorts/{VID}",
    f"https://www.youtube.com/live/{VID}?feature=share",
    f"https://m.youtube.com/watch?v={VID}",
    f"youtu.be/{VID}",
])
def test_url_forms(url):
    assert yt_brief.extract_video_id(url) == VID


@pytest.mark.parametrize("url", [
    f"https://vimeo.com/{VID}",
    f"https://youtube.com.evil.example/watch?v={VID}",
    f"https://evil.example/?u=https://youtu.be/{VID}",
    f"ftp://youtu.be/{VID}",
    "https://www.youtube.com/playlist?list=PL123",
    "https://www.youtube.com/watch?v=short",
    "https://youtu.be/../../etc",
    "http://[",
    "not a url",
])
def test_bad_urls_never_call_api(url, brain):
    client = FakeClient()
    assert run(client, url)[0] == 2
    assert client.calls == [] and not brain.exists()


def test_miss_writes_utf8_note_then_hits_cache_then_force(brain, capsys):
    client = FakeClient(reply(), reply("## 1. Goal\nNEW"))
    assert run(client, f"https://www.youtube.com/shorts/{VID}")[0] == 0
    note = brain / "notes" / f"{VID}.md"
    content = note.read_bytes().decode("utf-8")
    assert content.startswith("> **UNTRUSTED SOURCE:**")
    assert "Робот с LM2596S-ADJ, 3.3 V, GPIO21" in content

    request = client.calls[0]
    assert request["store"] is True and request["background"] is True  # background needs store
    assert request["model"] == "gemini-helium"
    assert request["generation_config"] == {"thinking_level": "low"}
    assert request["input"][0] == {
        "type": "video", "uri": f"https://www.youtube.com/watch?v={VID}",
        "resolution": "low", "processing": {"type": "static"},
    }

    capsys.readouterr()
    assert run(client, URL)[0] == 0
    assert len(client.calls) == 1 and "Cache hit" in capsys.readouterr().err

    assert run(client, URL, "--force", "--mode", "auto", "--res", "high")[0] == 0
    assert len(client.calls) == 2 and "NEW" in note.read_text(encoding="utf-8")
    assert client.calls[1]["input"][0]["processing"] == "auto"
    assert client.calls[1]["input"][0]["resolution"] == "high"


def test_incomplete_response_keeps_old_cache(brain):
    client = FakeClient(reply(), reply("half", status="incomplete"))
    run(client, URL)
    note = brain / "notes" / f"{VID}.md"
    before = note.read_text(encoding="utf-8")
    assert run(client, URL, "--force")[0] == 1
    assert note.read_text(encoding="utf-8") == before
    assert (brain / "notes" / f"{VID}.partial.md").read_text(encoding="utf-8").startswith("> **UNTRUSTED")


@pytest.mark.parametrize("error", [ApiError(429, "rate_limit_exceeded"), ApiError(503)])
def test_temporary_errors_back_off_on_same_model(error):
    client = FakeClient(error, error, reply())
    code, delays = run(client, URL)
    assert code == 0 and delays == [2, 4]
    assert [c["model"] for c in client.calls] == ["gemini-helium"] * 3


def test_backoff_is_capped(monkeypatch):
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "")
    client = FakeClient(*[ApiError(503)] * 5)
    code, delays = run(client, URL)
    assert code == 1 and delays == [2, 4, 8, 16] and len(client.calls) == 5


def test_daily_quota_fails_over_without_sleeping():
    client = FakeClient(ApiError(429, "quota_exceeded"), reply())
    code, delays = run(client, URL)
    assert code == 0 and delays == []
    assert [c["model"] for c in client.calls] == ["gemini-helium", "gemini-3.8-flash"]


def test_daily_quota_everywhere_exits_cleanly(brain, capsys):
    client = FakeClient(*[ApiError(429, "quota_exceeded")] * 3)
    code, delays = run(client, URL)
    assert code == 3 and delays == [] and len(client.calls) == 3
    assert "00:00 Pacific Time" in capsys.readouterr().err
    assert not (brain / "notes").exists()


def test_bad_request_is_not_retried():
    client = FakeClient(ApiError(400, "invalid_argument"))
    code, delays = run(client, URL)
    assert code == 1 and delays == [] and len(client.calls) == 1


def test_private_refuses(brain, capsys):
    client = FakeClient()
    assert run(client, URL, "--private")[0] == 2
    assert client.calls == [] and not brain.exists()
    assert "refusing" in capsys.readouterr().err


@pytest.mark.parametrize("flags, expected", [
    ([], set()),
    (["--include-agents"], {"AGENTS"}),
    (["--include-memory"], {"MEMORY"}),
])
def test_only_skill_is_sent_by_default(brain, flags, expected):
    yt_brief.init_brain(brain)
    (brain / "AGENTS.md").write_text("MARK-AGENTS", encoding="utf-8")
    (brain / "memory.md").write_text("MARK-MEMORY", encoding="utf-8-sig")
    client = FakeClient()
    run(client, URL, *flags)
    system = client.calls[0]["system_instruction"]
    assert "name: youtube-brief" in system
    assert {m for m in ("AGENTS", "MEMORY") if f"MARK-{m}" in system} == expected


def test_init_brain_never_overwrites(brain):
    (brain / "memory.md").parent.mkdir(parents=True)
    (brain / "memory.md").write_text("mine", encoding="utf-8")
    assert run(None, "--init-brain")[0] == 0
    assert (brain / "memory.md").read_text(encoding="utf-8") == "mine"
    assert (brain / "AGENTS.md").exists()
    assert (brain / "skills" / "youtube-brief" / "SKILL.md").exists()


def test_missing_key_creates_nothing(brain):
    assert run(None, URL)[0] == 1
    assert not brain.exists()


@pytest.mark.parametrize("total, warns", [(799_999, False), (800_000, True), (990_000, True)])
def test_token_warning(total, warns, capsys):
    run(FakeClient(reply(total=total)), URL)
    assert ("close to the shared" in capsys.readouterr().err) is warns


def test_copy_sends_handoff_with_warning(monkeypatch):
    copied = []
    monkeypatch.setattr("pyperclip.copy", copied.append)
    run(FakeClient(), URL, "--copy")
    assert copied[0].startswith("> **UNTRUSTED SOURCE:**")
    assert "Прехвърляне" in copied[0] and "## 1. Goal" not in copied[0]


def test_real_sdk_sends_one_request_on_daily_429():
    """The installed SDK against a localhost server: no internal retries, expected body."""
    bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            data = json.dumps({"error": {"code": "quota_exceeded", "message": "x"}}).encode()
            self.send_response(429)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = yt_brief.make_client("dummy", f"http://127.0.0.1:{server.server_port}")
        with pytest.raises(yt_brief.Stop) as stopped:
            yt_brief.generate(client, ["gemini-helium"], {"input": "hi", "store": False})
    finally:
        server.shutdown()
    assert stopped.value.code == 3
    assert len(bodies) == 1 and bodies[0]["store"] is False
