"""HTTP routes for the Study RAG tab and the optional Notebook push."""
from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import chat
import notebook
import study
import yt_brief
from chat_api import read_body
from render import render


class Question(BaseModel):
    question: str = Field(max_length=20_000)
    model: str = Field("", max_length=80)
    category: str = Field("", max_length=20)
    subject: str = Field("", max_length=80)
    private: bool = False


class Push(BaseModel):
    kind: Literal["note", "chat", "doc", "url", "text"]
    ref: str = Field("", max_length=2000)  # video ID, chat ID, document ID or URL
    text: str = Field("", max_length=1_000_000)
    title: str = Field("", max_length=500)
    notebook: str = Field("", max_length=200)
    new_title: str = Field("", max_length=500)


def push_parts(body: Push) -> list[tuple]:
    """Turn a request into (method, arguments) calls on the Notebook client."""
    if body.kind == "note":
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", body.ref):
            raise yt_brief.Stop("Invalid video ID.", 2)
        path = yt_brief.brain_dir() / "notes" / f"{body.ref}.md"
        if not path.is_file():
            raise yt_brief.Stop("No saved note for this video.", 2, "not_found")
        return [("add_url", f"https://www.youtube.com/watch?v={body.ref}"),
                ("add_markdown", f"Notes {body.ref}", path.read_text(encoding="utf-8-sig"))]
    if body.kind == "chat":
        if not body.ref.isdigit():
            raise yt_brief.Stop("Invalid chat ID.", 2)
        return [("add_markdown", f"Chat handoff {body.ref}", chat.export_markdown(int(body.ref)))]
    if body.kind == "doc":
        row = study.local_copy(body.ref)
        extension = "." + row["local_copy_path"].rsplit(".", 1)[-1]
        with open(row["local_copy_path"], "rb") as handle:
            data = handle.read()
        if extension == ".pdf":
            return [("add_file", row["filename"], "application/pdf", data)]
        return [("add_markdown", row["filename"], data.decode("utf-8-sig"))]
    if body.kind == "url":
        return [("add_url", body.ref)]
    return [("add_markdown", body.title or "BridgeHub text", body.text)]


def create_router(client, busy, notebook_transport=None) -> APIRouter:
    router = APIRouter(prefix="/api")

    def locked(action):
        if not busy.acquire(blocking=False):
            raise yt_brief.Stop("Another request is running. Wait for it to finish.", 2, "busy")
        try:
            return action()
        finally:
            busy.release()

    @router.get("/study/config")
    def config():
        yt_brief.load_env()
        names = study.models()
        return {"models": names, "default_model": names[0], "categories": study.CATEGORIES}

    @router.get("/study/documents")
    def documents():
        yt_brief.load_env()
        return study.list_documents(client)

    @router.post("/study/documents")
    async def add(name: str, category: str, request: Request, subject: str = "", private: bool = False):
        if private:
            raise yt_brief.Stop(yt_brief.PRIVATE_REFUSAL, 2, "private")
        yt_brief.load_env()
        chat.check_name(name)
        data = await read_body(request, study.MAX_PDF)
        return await run_in_threadpool(
            locked, lambda: study.add_document(name, data, category, subject, client))

    @router.delete("/study/documents/{doc_id}")
    def remove(doc_id: str):
        yt_brief.load_env()
        locked(lambda: study.delete_document(doc_id, client))
        return {"deleted": doc_id}

    @router.post("/study/ask")
    def ask(body: Question):
        if body.private:
            raise yt_brief.Stop(yt_brief.PRIVATE_REFUSAL, 2, "private")
        yt_brief.load_env()
        result = locked(lambda: study.ask(
            body.question, model=body.model, category=body.category, subject=body.subject, client=client))
        return {**result, "html": render(result["answer"])}

    @router.get("/notebook/status")
    def state():
        yt_brief.load_env()
        return notebook.status()

    @router.get("/notebook/notebooks")
    def notebooks():
        yt_brief.load_env()
        return notebook.Notebook(notebook_transport).notebooks()

    @router.post("/notebook/push")
    def push(body: Push):
        yt_brief.load_env()
        parts = push_parts(body)  # validated before a token is fetched
        api = notebook.Notebook(notebook_transport)
        target = body.notebook or api.create(body.new_title)
        sources = [getattr(api, method)(target, *arguments) for method, *arguments in parts]
        return {"notebook": target, "sources": sources}

    return router
