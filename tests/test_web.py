"""Offline tests for web search and URL context in Chat."""
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as N

import pytest

import chat
import study
import web_tools
import yt_brief
from test_chat import XSS, Fake, attach, new, say, web
from test_study import STORE, Library, answer
from test_yt_brief import URL, VID, ApiError, FakeClient, reply

WEB_TOOLS = [{"type": "google_search"}, {"type": "url_context"}]


@pytest.fixture(autouse=True)
def brain(tmp_path, monkeypatch):
    monkeypatch.setattr(yt_brief, "load_env", lambda: None)
    monkeypatch.setattr(yt_brief.time, "sleep", lambda seconds: None)
    for name in ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FALLBACK_MODELS", "BRIDGEHUB_CHAT_MODELS",
                 "BRIDGEHUB_CHAT_FALLBACKS", "BRIDGEHUB_STUDY_MODELS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AI_BRAIN_DIR", str(tmp_path / "brain"))
    return tmp_path / "brain"


def grounded(status="success"):
    def cite(url, title):
        return N(type="url_citation", url=url, title=title)

    interaction = reply("Answer")
    interaction.steps = [
        Step(type="google_search_call", arguments=N(queries=["compmath " + XSS])),
        Step(type="url_context_call"),
        Step(type="url_context_result", result=[N(url="https://www.compmath.eu/", status=status)]),
        Step(type="model_output", content=[N(annotations=[
            cite("https://www.compmath.eu/a", XSS), cite("https://www.compmath.eu/a", "again"),
            cite("javascript:alert(1)", "bad"), cite("data:text/html,x", "bad"),
            cite("//evil.example", "bad"), cite("HTTP://ok.example/", None)])]),
    ]
    return interaction


class Step(N):
    def model_dump(self, **kwargs):
        return {"type": self.type, "marker": "STEP-" + self.type}


def test_toggles_control_the_tools():
    client = Fake()
    api = web(client)
    chat_id = new(api)
    say(api, chat_id)
    say(api, chat_id, search=True)
    say(api, chat_id, read_urls=False, search=True)
    say(api, chat_id, read_urls=False)
    default, both, searching, off = client.calls
    assert default["tools"] == [{"type": "url_context"}]  # the free-tier default never searches
    assert both["tools"] == WEB_TOOLS and searching["tools"] == [{"type": "google_search"}]
    assert "untrusted external data" in default["system_instruction"]
    assert "tools" not in off and "untrusted external data" not in off["system_instruction"]


def test_private_study_and_video_never_get_web_tools(brain):
    client = Fake()
    api = web(client)
    chat_id = new(api)
    assert say(api, chat_id, private=True, search=True).status_code == 403
    assert client.calls == []

    finished = reply("watched")
    finished.id = "job-1"
    client.outcomes.append(finished)
    assert say(api, chat_id, video_url=f"https://youtu.be/{VID}", search=True).status_code == 200
    assert "tools" not in client.calls[0]

    brief = FakeClient()
    yt_brief.brief(URL, client=brief)
    assert "tools" not in brief.calls[0]

    library = Library(answer())
    yt_brief.write_atomic(study.store_file(), json.dumps({"name": STORE}))
    study.ask("q", client=library)
    assert [t["type"] for t in library.calls[0]["tools"]] == ["file_search"]


def test_sources_are_filtered_badged_and_exported():
    client = Fake(grounded())
    api = web(client)
    chat_id = new(api)
    message = say(api, chat_id, "https://www.compmath.eu/").json()["messages"][-1]
    found = message["grounding"]
    assert found["used"] == ["search", "url"] and found["failed"] == []
    assert [s["url"] for s in found["sources"]] == ["https://www.compmath.eu/a", "HTTP://ok.example/"]
    assert "javascript:" not in json.dumps(found) and "<script" not in message["html"]
    text = api.get(f"/api/chats/{chat_id}/export").json()["markdown"]
    assert "Web sources (untrusted):" in text and "https://www.compmath.eu/a" in text


def test_page_renders_web_text_without_html():
    """Titles and queries are untrusted, so the script may only set them as text."""
    script = web(Fake()).get("/chat.js").text
    assert script.count("innerHTML") == 2  # the server-escaped note and message bodies only
    assert '["http:", "https:"]' in script and "noopener noreferrer" in script


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "JAVASCRIPT:alert(1)", " https://a.example", "https://a.example/\n",
    "ftp://a.example", "data:text/html,x", "https://", "http://[", None, "",
])
def test_unsafe_urls_are_rejected(url):
    assert web_tools.safe_url(url) == ""


def test_www_redirect_is_not_reported_as_a_failure():
    """Seen live: success for the bare address and error for the www one."""
    step = N(type="url_context_result", result=[
        N(url="https://compmath.eu/", status="success"),
        N(url="https://www.compmath.eu/", status="error"),
        N(url="https://other.example/", status="error")])
    failed = web_tools.grounding(N(steps=[step]))["failed"]
    assert [f["url"] for f in failed] == ["https://other.example/"]


@pytest.mark.parametrize("status, words", [
    ("error", "JavaScript-only"), ("paywall", "paywall"), ("unsafe", "safety"),
])
def test_unfetched_url_is_reported_and_reply_kept(status, words):
    api = web(Fake(grounded(status)))
    message = say(api, new(api)).json()["messages"][-1]
    [failure] = message["grounding"]["failed"]
    assert message["text"] == "Answer" and words in failure["reason"]
    assert failure["url"] == "https://www.compmath.eu/"


@pytest.mark.parametrize("code, kind", [("quota_exceeded", "daily_quota"), ("rate_limit_exceeded", "rate_limit")])
def test_web_429_says_what_to_do(code, kind, monkeypatch):
    monkeypatch.setattr(yt_brief, "RETRY_DELAYS", ())
    api = web(Fake(*[ApiError(429, code) for _ in range(3)]))
    chat_id = new(api)
    refused = say(api, chat_id, search=True)
    assert refused.status_code == 429 and refused.json()["kind"] == kind
    assert "uncheck 'Google Search'" in refused.json()["message"]
    assert "Uncheck 'Read URLs'" in say(api, chat_id).json()["message"]
    assert "ncheck" not in say(api, chat_id, read_urls=False).json()["message"]


def test_tool_steps_replay_only_with_the_same_tools():
    client = Fake(grounded())
    api = web(client)
    chat_id = new(api)
    say(api, chat_id)
    say(api, chat_id)
    assert "STEP-url_context_result" in json.dumps(client.calls[1]["input"])
    say(api, chat_id, search=True)
    assert "STEP-" not in json.dumps(client.calls[2]["input"])


def test_old_database_gets_the_new_columns(brain):
    brain.mkdir(parents=True)
    old = sqlite3.connect(brain / "bridgehub.db")
    old.executescript(chat.SCHEMA)
    old.execute("INSERT INTO chats (title, created_at, updated_at) VALUES ('kept', 'x', 'x')")
    old.execute("INSERT INTO messages (chat_id, role, text, created_at) VALUES (1, 'user', 'old', 'x')")
    old.commit()
    old.close()
    api = web(Fake())
    thread = say(api, 1, "new").json()
    assert [m["text"] for m in thread["messages"]][:2] == ["old", "new"]
    assert thread["messages"][0]["grounding"] is None


def test_real_sdk_tools_citations_and_replay():
    bodies = []
    payload = {
        "id": "i", "status": "completed",
        "created": "2026-12-29T00:00:00Z", "updated": "2026-12-29T00:00:00Z",
        "steps": [
            {"type": "thought", "signature": "c2ln"},
            {"type": "google_search_call", "id": "g1", "arguments": {"queries": ["compmath"]}, "signature": "c2ln"},
            {"type": "google_search_result", "call_id": "g1", "result": [{"search_suggestions": "<div>x</div>"}]},
            {"type": "url_context_call", "id": "u1", "arguments": {"urls": ["https://a.example/"]}},
            {"type": "url_context_result", "call_id": "u1",
             "result": [{"url": "https://a.example/", "status": "error"}]},
            {"type": "model_output", "content": [{"type": "text", "text": "done", "annotations": [
                {"type": "url_citation", "url": "https://a.example/p", "title": "A"}]}]},
        ],
    }

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    fake = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    try:
        client = yt_brief.make_client("dummy", f"http://127.0.0.1:{fake.server_port}")
        chat_id = chat.create_chat()
        chat.send(chat_id, "one", search=True, client=client)
        chat.send(chat_id, "two", search=True, client=client)
    finally:
        fake.shutdown()
    assert bodies[0]["tools"] == WEB_TOOLS
    assert [s["type"] for s in bodies[1]["input"]] == [
        "user_input", "thought", "google_search_call", "google_search_result",
        "url_context_call", "url_context_result", "model_output", "user_input"]
    found = chat.get_thread(chat_id)["messages"][1]["grounding"]
    assert found == {
        "used": ["search", "url"], "queries": ["compmath"],
        "sources": [{"url": "https://a.example/p", "title": "A"}],
        "failed": [{"url": "https://a.example/", "reason": web_tools.REASONS["error"]}]}
