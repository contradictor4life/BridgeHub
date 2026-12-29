"""HTTP routes for the Chat tab. server.py supplies the Host and Origin checks."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import chat
import yt_brief
from render import render


class NewChat(BaseModel):
    title: str = Field("", max_length=200)
    video_id: str = Field("", max_length=20)


class Rename(BaseModel):
    title: str = Field(max_length=200)


class Turn(BaseModel):
    text: str = Field(max_length=100_000)
    model: str = Field("", max_length=80)
    thinking: Literal["low", "medium", "high"] = "low"
    skill: str = Field("", max_length=80)
    include_agents: bool = False
    include_memory: bool = False
    video_url: str = Field("", max_length=500)
    reupload: bool = False
    private: bool = False
    read_urls: bool = True  # url_context
    search: bool = False  # google_search, not on the free tier


class Memory(BaseModel):
    text: str = Field(max_length=2000)


def payload(chat_id: int) -> dict:
    thread = chat.get_thread(chat_id)
    seed = thread.pop("seed")
    thread["seed_html"] = render(seed) if seed else ""
    for message in thread["messages"]:
        message["html"] = render(message["text"])  # escapes everything, see render.py
    return thread


async def read_body(request: Request, limit: int) -> bytes:
    """A raw upload body with a size cap, so no multipart dependency is needed."""
    data = bytearray()
    async for block in request.stream():
        data += block
        if len(data) > limit:
            raise yt_brief.Stop(f"The file is over {limit // 1024 // 1024} MB.", 2)
    return bytes(data)


def create_router(client, busy, poll_window) -> APIRouter:
    """`busy` is shared with /api/brief: one model request at a time."""
    router = APIRouter(prefix="/api")

    def locked(action):
        if not busy.acquire(blocking=False):
            raise yt_brief.Stop("Another request is running. Wait for it to finish.", 2, "busy")
        try:
            return action()
        finally:
            busy.release()

    def respond(chat_id: int):
        thread = payload(chat_id)
        return JSONResponse(thread, 202) if thread["pending"] else thread

    @router.get("/chat/config")
    def config():
        yt_brief.load_env()
        names = chat.models()
        return {"models": names, "default_model": names[0], "skills": chat.skills()}

    @router.get("/chats")
    def chats():
        yt_brief.load_env()
        return chat.list_chats()

    @router.post("/chats")
    def new_chat(body: NewChat):
        yt_brief.load_env()
        return payload(chat.create_chat(body.title, body.video_id))

    @router.get("/chats/{chat_id}")
    def one(chat_id: int):
        yt_brief.load_env()
        return payload(chat_id)

    @router.patch("/chats/{chat_id}")
    def rename(chat_id: int, body: Rename):
        yt_brief.load_env()
        chat.rename_chat(chat_id, body.title)
        return payload(chat_id)

    @router.delete("/chats/{chat_id}")
    def delete(chat_id: int):
        yt_brief.load_env()
        locked(lambda: chat.delete_chat(chat_id, client))
        return {"deleted": chat_id}

    @router.post("/chats/{chat_id}/messages")
    def send(chat_id: int, body: Turn):
        yt_brief.load_env()
        locked(lambda: chat.send(chat_id, client=client, **body.model_dump()))
        return respond(chat_id)

    @router.post("/chats/{chat_id}/resume")
    def resume(chat_id: int):
        yt_brief.load_env()
        try:
            locked(lambda: chat.resume(chat_id, poll_window(), client))
        except yt_brief.Stop as stopped:
            if stopped.kind != "still_running":
                raise
        return respond(chat_id)

    @router.post("/chats/{chat_id}/files")
    async def attach(chat_id: int, name: str, request: Request, private: bool = False):
        if private:
            raise yt_brief.Stop(yt_brief.PRIVATE_REFUSAL, 2, "private")
        yt_brief.load_env()
        chat.check_name(name)
        data = await read_body(request, chat.MAX_UPLOAD)
        return await run_in_threadpool(chat.add_file, chat_id, name, data)

    @router.delete("/chats/{chat_id}/files/{file_id}")
    def detach(chat_id: int, file_id: str):
        yt_brief.load_env()
        chat.remove_attachment(chat_id, file_id)
        return {"deleted": file_id}

    @router.get("/chats/{chat_id}/export")
    def export(chat_id: int):
        yt_brief.load_env()
        return {"markdown": chat.export_markdown(chat_id)}

    @router.post("/chats/{chat_id}/export")
    def save(chat_id: int):
        yt_brief.load_env()
        return {"path": str(chat.save_export(chat_id))}

    @router.post("/memory")
    def remember(body: Memory):
        yt_brief.load_env()
        return {"added": chat.remember(body.text)}

    return router
