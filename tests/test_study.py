"""Offline tests: chat export, Study library (fake File Search) and Notebook push (fake HTTP)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as N

import httpx
import pytest
from fastapi.testclient import TestClient

import chat
import notebook
import server
import study
import yt_brief
from test_chat import BASE, PDF, XSS, Fake, attach, new, say, save_note
from test_yt_brief import VID, ApiError, reply

STORE = "fileSearchStores/study-1"


class Library:
    """Fake client with file_search_stores, operations and interactions."""

    def __init__(self, *outcomes, states=(), error=None, polls=1):
        self.outcomes, self.states, self.error, self.polls = list(outcomes), list(states), error, polls
        self.created, self.uploads, self.deleted, self.calls, self.docs = [], [], [], [], {}
        self.file_search_stores = N(
            create=self.create_store, upload_to_file_search_store=self.upload,
            documents=N(get=self.get_doc, list=lambda parent: list(self.docs.values()), delete=self.delete_doc))
        self.operations = N(get=self.get_operation)
        self.interactions = N(create=self.create)

    def create_store(self, config):
        self.created.append(config)
        return N(name=STORE)

    def upload(self, file_search_store_name, file, config):
        self.uploads.append((file_search_store_name, file, config))
        name = f"{STORE}/documents/doc{len(self.uploads)}"
        meta = [N(**m) for m in config["custom_metadata"]]
        self.docs[name] = N(name=name, display_name=config["display_name"], custom_metadata=meta,
                            state=self.states.pop(0) if self.states else "STATE_ACTIVE", size_bytes=10)
        self.left, self.last = self.polls, name
        return self.operation()

    def operation(self):
        done = self.left <= 0
        return N(done=done, error=self.error if done else None, response=N(document_name=self.last))

    def get_operation(self, operation):
        self.left -= 1
        return self.operation()

    def get_doc(self, name):
        return self.docs[name]

    def delete_doc(self, name, config):
        assert config == {"force": True}
        self.deleted.append(name)
        self.docs.pop(name, None)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def answer(text="3.3 V", snippet="Dropout 1.2 V " + XSS):
    interaction = reply(text)
    citation = N(type="file_citation", file_name="x", custom_metadata={"filename": "lm2596.pdf"},
                 page_number=4, source=snippet)
    interaction.steps = [N(type="file_search_result"),
                         N(type="model_output", content=[N(annotations=[citation, citation])])]
    return interaction


@pytest.fixture(autouse=True)
def brain(tmp_path, monkeypatch):
    monkeypatch.setattr(yt_brief, "load_env", lambda: None)
    monkeypatch.setattr(yt_brief.time, "sleep", lambda seconds: None)
    for name in ("GEMINI_API_KEY", "BRIDGEHUB_STUDY_MODELS", "BRIDGEHUB_CHAT_MODELS",
                 "BRIDGEHUB_CHAT_FALLBACKS", "NOTEBOOK_GCP_PROJECT_ID", "NOTEBOOK_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(notebook.shutil, "which", lambda name: None)
    monkeypatch.setenv("AI_BRAIN_DIR", str(tmp_path / "brain"))
    return tmp_path / "brain"


def web(client=None, transport=None):
    app = server.create_app(8765, client=client, notebook_transport=transport)
    return TestClient(app, base_url=BASE, headers={"Origin": BASE})


def add(api, name="lm2596.pdf", data=PDF, category="datasheet", subject="Power", **extra):
    return api.post("/api/study/documents", content=data,
                    params={"name": name, "category": category, "subject": subject, **extra})


# --- export ----------------------------------------------------------------

NOTE = """## 1. Goal
Buck board

## 4. Explicit vs inferred, open unknowns
**Explicit (stated/shown in video)**
* `LM2596S-ADJ` at `3.3 V`, `GPIO21`, I2C @ 400 kHz, fw v2.1.3 (`12:50`)
**Inferred**
* probably 7-DOF
**Open unknowns**
* encoder pinout

## Claude handoff
x
"""


def test_export_is_verbatim_and_sorted_by_certainty(brain):
    save_note(brain, NOTE)
    error = "    E (312) i2c: ESP_ERR_TIMEOUT 0x107\n        at main.c:42 <b>&\"'"
    api = web(Fake(reply("Use `TXB0108PWR`, not TXB0104.")))
    chat_id = api.post("/api/chats", json={"video_id": VID}).json()["id"]
    thread = say(api, chat_id, error + "\n\n").json()
    assert "<b>" not in thread["messages"][0]["html"]
    text = api.get(f"/api/chats/{chat_id}/export").json()["markdown"]
    assert error in text and "Use `TXB0108PWR`, not TXB0104." in text
    confirmed, rest = text.split("## Inferred (unverified)")
    inferred, unknown = rest.split("## Open unknowns", 1)
    assert "`LM2596S-ADJ` at `3.3 V`, `GPIO21`, I2C @ 400 kHz, fw v2.1.3 (`12:50`)" in confirmed
    assert "probably 7-DOF" not in confirmed and "probably 7-DOF" in inferred
    assert "encoder pinout" in unknown.split("## Saved video note")[0]


def test_export_without_a_note_claims_no_confirmed_facts(brain):
    api = web(Fake(reply("guess")))
    chat_id = new(api)
    say(api, chat_id)
    text = api.get(f"/api/chats/{chat_id}/export").json()["markdown"]
    assert "None recorded. Verify" in text.split("## Inferred")[0]
    assert "guess" not in text.split("## Conversation")[0]


# --- study library -----------------------------------------------------------

def test_one_store_metadata_and_indexing_poll(brain):
    library = Library(polls=2)
    api = web(library)
    assert api.get("/api/study/documents").json() == []
    assert add(api).status_code == 200
    assert add(api, "Лекция_1.md", "Въведение".encode(), "iki", "Компютърно зрение").status_code == 200
    assert add(api, "top.sv", b"module top; endmodule", "note", "").status_code == 200
    assert len(library.created) == 1 and study.store_name() == STORE
    assert {store for store, _, _ in library.uploads} == {STORE}
    assert [config["mime_type"] for *_, config in library.uploads] == [
        "application/pdf", "text/markdown", "text/plain"]
    assert all(path.isascii() or "brain" in path for _, path, _ in library.uploads)
    meta = {m["key"]: m["string_value"] for m in library.uploads[1][2]["custom_metadata"]}
    assert meta == {"category": "iki", "filename": "Лекция_1.md", "subject": "Компютърно зрение"}
    listed = api.get("/api/study/documents").json()
    assert {d["filename"] for d in listed} == {"lm2596.pdf", "Лекция_1.md", "top.sv"}
    assert add(api).status_code == 400 and len(library.uploads) == 3  # same content twice


def test_delete_removes_document_and_copy(brain):
    library = Library()
    api = web(library)
    doc = add(api).json()
    assert len(list((brain / "study").iterdir())) == 1
    assert api.delete(f"/api/study/documents/{doc['id']}").status_code == 200
    assert library.deleted == [f"{STORE}/documents/doc1"] and list((brain / "study").iterdir()) == []
    assert api.delete("/api/study/documents/bad%2e%2e").status_code == 404


@pytest.mark.parametrize("library", [
    Library(error={"message": "bad pdf"}),
    Library(states=["STATE_FAILED"]),
])
def test_failed_indexing_is_cleaned_up(brain, library):
    api = web(library)
    assert add(api).status_code == 502
    assert list((brain / "study").iterdir()) == [] and study.local_rows() == {}


@pytest.mark.parametrize("name, data, category, subject", [
    ("../x.md", b"x", "iki", ""), ("a\\b.md", b"x", "iki", ""), ("x.exe", b"MZ", "iki", ""),
    ("photo.png", b"\x89PNG\r\n\x1a\n", "iki", ""), ("fake.pdf", b"text", "datasheet", ""),
    ("bin.c", b"a\x00", "note", ""), ("ok.md", b"x", "secret", ""), ("ok.md", b"x", "iki", 'a" OR b="'),
])
def test_bad_uploads_never_reach_google(brain, name, data, category, subject):
    library = Library()
    assert add(web(library), name, data, category, subject).status_code == 400
    assert library.created == [] and library.uploads == []


def test_private_is_refused(brain):
    library = Library()
    api = web(library)
    assert add(api, private=True).status_code == 403
    assert api.post("/api/study/ask", json={"question": "q", "private": True}).status_code == 403
    assert library.created == [] and library.calls == []


def test_question_uses_only_file_search(brain):
    library = Library(answer("Use 3.3 V " + XSS), answer(), ApiError(429, "quota_exceeded"))
    api = web(library)
    assert api.post("/api/study/ask", json={"question": "q"}).status_code == 400  # nothing indexed
    add(api)
    result = api.post("/api/study/ask", json={"question": "Vout?", "category": "datasheet", "subject": "Power"}).json()
    request = library.calls[0]
    assert request["model"] == "gemini-3.8-flash" and request["store"] is False
    assert request["tools"] == [{
        "type": "file_search", "file_search_store_names": [STORE],
        "metadata_filter": 'category="datasheet" AND subject="Power"'}]
    assert "<script" not in result["html"] and "<img" not in result["html"]
    [source] = result["sources"]
    assert source["filename"] == "lm2596.pdf" and source["page"] == 4
    assert "lm2596.pdf, page 4" in result["handoff"] and "> Dropout 1.2 V" in result["handoff"]

    api.post("/api/study/ask", json={"question": "q", "model": "gemini-helium"})
    assert "metadata_filter" not in library.calls[1]["tools"][0]
    assert api.post("/api/study/ask", json={"question": "q"}).json()["kind"] == "daily_quota"
    assert all([t["type"] for t in c["tools"]] == ["file_search"] for c in library.calls)


def test_real_sdk_file_search_request_and_citations(brain):
    bodies = []
    payload = {
        "id": "i", "status": "completed",
        "created": "2026-12-29T00:00:00Z", "updated": "2026-12-29T00:00:00Z",
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": "3.3 V", "annotations": [
            {"type": "file_citation", "file_name": "a.pdf", "source": "chunk", "page_number": 2}]}]}],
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
        yt_brief.write_atomic(study.store_file(), json.dumps({"name": STORE}))
        client = yt_brief.make_client("dummy", f"http://127.0.0.1:{fake.server_port}")
        result = study.ask("Vout?", category="iki", client=client)
    finally:
        fake.shutdown()
    assert bodies[0]["tools"] == [{"type": "file_search", "file_search_store_names": [STORE],
                                   "metadata_filter": 'category="iki"'}]
    assert result["sources"] == [{"filename": "a.pdf", "page": 2, "snippet": "chunk"}]


# --- notebook push -----------------------------------------------------------

def notebook_api(requests, states=("PROCESSING", "ACTIVE")):
    pending = list(states)

    def handle(request):
        requests.append(request)
        path = request.url.path
        source = "notebooks/nb1/sources/s1"
        if request.method == "GET" and path == "/v1/notebooks":
            return httpx.Response(200, json={"notebooks": [{"name": "notebooks/nb1", "displayName": "ИКИ"}]})
        if request.method == "POST" and path == "/v1/notebooks":
            return httpx.Response(200, json={"name": "notebooks/nb2"})
        if path.endswith("sources:upload"):
            return httpx.Response(200, json={"source": {"name": source, "state": "PROCESSING"}})
        if request.method == "POST":
            return httpx.Response(200, json={"name": source, "state": "PROCESSING"})
        return httpx.Response(200, json={"name": source, "state": pending.pop(0) if pending else "ACTIVE",
                                         "error": {"message": "no transcript"}})

    return httpx.MockTransport(handle)


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setenv("NOTEBOOK_GCP_PROJECT_ID", "my-project")
    monkeypatch.setenv("NOTEBOOK_ACCESS_TOKEN", "ya29.SECRET-TOKEN")
    monkeypatch.setenv("GEMINI_API_KEY", "GEMINI-SECRET")


def test_unconfigured_notebook_is_disabled_without_breaking_anything(brain):
    requests = []
    api = web(transport=notebook_api(requests))
    state = api.get("/api/notebook/status").json()
    assert state["available"] is False and "NOTEBOOK_GCP_PROJECT_ID" in state["hint"]
    assert api.get("/api/notebook/notebooks").status_code == 409
    assert api.post("/api/notebook/push", json={"kind": "url", "ref": "https://a.example"}).status_code == 409
    assert requests == [] and api.get("/api/notes").status_code == 200


def test_push_note_uses_oauth_only_and_polls(brain, signed_in):
    requests = []
    save_note(brain, "## 1. Goal\nRobot")
    api = web(transport=notebook_api(requests))
    assert api.get("/api/notebook/status").json() == {"available": True, "hint": ""}
    assert api.get("/api/notebook/notebooks").json() == [{"name": "notebooks/nb1", "title": "ИКИ"}]
    response = api.post("/api/notebook/push", json={"kind": "note", "ref": VID, "new_title": "Builds"})
    assert response.json()["notebook"] == "notebooks/nb2"
    assert [s["state"] for s in response.json()["sources"]] == ["ACTIVE", "ACTIVE"]
    for request in requests:
        assert request.url.host == "notebook.googleapis.com"
        assert request.headers["authorization"] == "Bearer ya29.SECRET-TOKEN"
        assert request.headers["x-goog-user-project"] == "my-project"
        assert "GEMINI-SECRET" not in str(request.headers) + str(request.url) + request.content.decode("latin-1")
    bodies = [json.loads(r.content) for r in requests if r.method == "POST"]
    assert bodies[1] == {"web_content": {"url": f"https://www.youtube.com/watch?v={VID}"}}
    assert bodies[2]["mime_type"] == "text/markdown" and "Robot" in bodies[2]["text_content"]["content"]
    assert "SECRET-TOKEN" not in response.text


def test_push_library_pdf_is_a_multipart_upload(brain, signed_in):
    requests = []
    api = web(Library(), transport=notebook_api(requests))
    doc = add(api, "Схема.pdf").json()
    assert api.post("/api/notebook/push", json={"kind": "doc", "ref": doc["id"], "notebook": "notebooks/nb1"}).status_code == 200
    upload = requests[0]
    assert upload.url.path == "/upload/v1/notebooks/nb1/sources:upload"
    assert upload.headers["content-type"].startswith("multipart/related") and PDF in upload.content


def test_push_failures_are_clear_and_leak_nothing(brain, signed_in):
    requests = []
    failed = web(transport=notebook_api(requests, states=["FAILED"]))
    body = {"kind": "url", "ref": "https://youtu.be/" + VID, "notebook": "notebooks/nb1"}
    response = failed.post("/api/notebook/push", json=body)
    assert response.status_code == 502 and "no transcript" in response.json()["message"]

    def refuse(request):
        return httpx.Response(401, json={"error": {"message": "bad token ya29.SECRET-TOKEN"}})

    response = web(transport=httpx.MockTransport(refuse)).post("/api/notebook/push", json=body)
    assert "401" in response.text and "SECRET-TOKEN" not in response.text


@pytest.mark.parametrize("body", [
    {"kind": "url", "ref": "http://a.example", "notebook": "notebooks/nb1"},
    {"kind": "url", "ref": "https://a.example", "notebook": "notebooks/../../x"},
    {"kind": "note", "ref": "../../memory"},
    {"kind": "text", "text": "x" * 1_000_000 + "й", "notebook": "notebooks/nb1"},
])
def test_bad_push_input_sends_nothing(brain, signed_in, body):
    requests = []
    response = web(transport=notebook_api(requests)).post("/api/notebook/push", json=body)
    assert response.status_code in (400, 422) and requests == []
