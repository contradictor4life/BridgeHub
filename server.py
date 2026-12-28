"""Local web API and UI for yt_brief. Listens on 127.0.0.1 only."""
from __future__ import annotations

import os
import re
import sys
import threading
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import yt_brief
from chat_api import create_router
from render import render
from study_api import create_router as create_study_router

HOST = "127.0.0.1"  # never 0.0.0.0: there is no authentication
DEFAULT_PORT = 8765
POLL_WINDOW = 20  # seconds one request waits; the page asks again, which resumes the job
STATIC = Path(__file__).with_name("static")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
ERROR_STATUS = {"private": 403, "daily_quota": 429, "rate_limit": 429, "overloaded": 503,
                "not_found": 404, "busy": 409, "expired": 409,
                "notebook_setup": 409}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; "
                               "frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def port() -> int:
    yt_brief.load_env()
    return int(os.getenv("BRIDGEHUB_PORT") or DEFAULT_PORT)


class BriefRequest(BaseModel):
    url: str = Field(max_length=500)
    res: Literal["low", "high"] = "low"
    mode: Literal["static", "auto"] = "static"
    thinking: Literal["low", "medium", "high"] = "low"
    force: bool = False
    confirm_overwrite: bool = False
    include_agents: bool = False
    include_memory: bool = False
    private: bool = False


def note_meta(note: str) -> dict:
    """Read the header that yt_brief writes. Missing fields are left out."""
    header = note.split("\n## ", 1)[0]
    meta = {}
    if m := re.search(r"^- Model: (\S+) \(mode=(\w+), res=(\w+), thinking=(\w+)\)", header, re.M):
        meta.update(model=m[1], mode=m[2], res=m[3], thinking=m[4])
    if m := re.search(r"^- Created: (.+)$", header, re.M):
        meta["created"] = m[1].strip()
    if m := re.search(r"^- Tokens: .*\btokens=(\d+)", header, re.M):
        meta["total_tokens"] = int(m[1])
    if m := re.search(r"^## 1\. Goal\s*\n+(.+)$", note, re.M):
        meta["goal"] = m[1].strip()[:300]
    return meta


def note_payload(video_id: str, note: str) -> dict:
    handoff, has_handoff = yt_brief.handoff_text(note)
    return {
        "video_id": video_id,
        **note_meta(note),
        "html": render(note),
        "handoff": handoff,
        "has_handoff": has_handoff,
    }


def redact(message: str) -> str:
    key = os.getenv("GEMINI_API_KEY")
    return message.replace(key, "***") if key else message


def error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse({"kind": kind, "message": redact(message)}, status, SECURITY_HEADERS)


def create_app(listen_port: int = DEFAULT_PORT, client=None, stop=None,
               notebook_transport=None) -> FastAPI:
    """`client` and `stop` are injected by tests and by main()."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{listen_port}", f"localhost:{listen_port}"}
    origins = {f"http://{h}" for h in hosts}
    busy = threading.Lock()  # one analysis at a time protects the daily quota
    app.state.stop = stop

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Phase 3 hook: require an `Authorization: Bearer <token>` header here before allowing
        # any non-local host, then add that host and origin to the sets above.
        if request.headers.get("host") not in hosts:  # blocks DNS rebinding
            return error(403, "forbidden", "Unknown Host header.")
        origin = request.headers.get("origin")
        unsafe = request.method not in ("GET", "HEAD")
        # Browsers always send Origin on POST, so a missing one is refused too.
        if (origin is not None or unsafe) and origin not in origins:
            return error(403, "forbidden", "Request origin is not allowed.")
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(yt_brief.Stop)
    def stopped_cleanly(request: Request, stopped: yt_brief.Stop):
        status = ERROR_STATUS.get(stopped.kind, 400 if stopped.code == 2 else 502)
        return error(status, stopped.kind, str(stopped))

    app.include_router(create_router(client, busy, lambda: POLL_WINDOW))
    app.include_router(create_study_router(client, busy, notebook_transport))

    @app.get("/api/health")
    def health():
        yt_brief.load_env()
        return {
            "app": "bridgehub",
            "status": "ok",
            "busy": busy.locked(),
            "key_configured": bool(os.getenv("GEMINI_API_KEY")),
            "defaults": {
                "res": "low", "mode": "static", "thinking": "low",
                "model": os.getenv("GEMINI_MODEL") or yt_brief.DEFAULT_MODEL,
            },
        }

    @app.post("/api/brief")
    def make_brief(body: BriefRequest):
        if body.private:
            return error(403, "private", yt_brief.PRIVATE_REFUSAL)
        if not busy.acquire(blocking=False):
            return error(409, "busy", "An analysis is already running. Wait for it to finish.")
        try:
            yt_brief.load_env()
            video_id = yt_brief.extract_video_id(body.url)
            cached = yt_brief.brain_dir() / "notes" / f"{video_id}.md"
            pending = cached.with_suffix(".pending.json")
            if body.force and (cached.exists() or pending.exists()) and not body.confirm_overwrite:
                return error(409, "confirm_overwrite",
                             f"A saved note or running job for {video_id} exists and would be replaced.")
            result = yt_brief.brief(
                body.url, res=body.res, mode=body.mode, thinking=body.thinking,
                force=body.force, include_agents=body.include_agents,
                include_memory=body.include_memory, client=client, max_wait=POLL_WINDOW,
            )
            return {"cached": result.cached, **note_payload(result.video_id, result.note)}
        except yt_brief.Stop as stopped:
            if stopped.kind == "still_running":
                return JSONResponse({"kind": "pending"}, 202, SECURITY_HEADERS)
            status = ERROR_STATUS.get(stopped.kind, 400 if stopped.code == 2 else 502)
            return error(status, stopped.kind, str(stopped))
        except Exception as unexpected:  # keep details out of the response
            print(f"Unexpected error: {type(unexpected).__name__}", file=sys.stderr)
            return error(500, "error", f"Unexpected error: {type(unexpected).__name__}")
        finally:
            busy.release()

    @app.get("/api/notes")
    def list_notes():
        yt_brief.load_env()
        notes = []
        for path in (yt_brief.brain_dir() / "notes").glob("*.md"):
            if VIDEO_ID.fullmatch(path.stem):  # skips <id>.partial.md
                text = path.read_text(encoding="utf-8-sig", errors="replace")
                notes.append({"video_id": path.stem, **note_meta(text)})
        return sorted(notes, key=lambda n: n.get("created", ""), reverse=True)

    @app.get("/api/notes/{video_id}")
    def get_note(video_id: str):
        if not VIDEO_ID.fullmatch(video_id):
            raise HTTPException(400, "Invalid video ID.")
        yt_brief.load_env()
        path = yt_brief.brain_dir() / "notes" / f"{video_id}.md"
        if not path.is_file():
            raise HTTPException(404, "No saved note for this video.")
        return note_payload(video_id, path.read_text(encoding="utf-8-sig", errors="replace"))

    @app.get("/api/skills")
    def list_skills():
        yt_brief.load_env()
        found = (yt_brief.brain_dir() / "skills").glob("*/SKILL.md")
        return sorted(path.parent.name for path in found)

    @app.post("/api/shutdown")
    def shutdown(request: Request):
        if not request.client or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "Shutdown is only allowed from this computer.")
        if app.state.stop:
            app.state.stop()
        return {"status": "stopping"}

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app


def main() -> None:
    listen_port = port()
    app = create_app(listen_port)
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=listen_port, access_log=False))
    app.state.stop = lambda: setattr(server, "should_exit", True)
    server.run()


if __name__ == "__main__":
    main()
