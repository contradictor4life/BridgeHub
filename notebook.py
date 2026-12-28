"""Optional push-only client for Google's official Gemini Notebook API (Public Preview).

It uses an OAuth token and a Cloud project ID, never GEMINI_API_KEY. The API can create
notebooks and add sources. It cannot query them or generate audio.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import time
from urllib.parse import urlsplit

import httpx

import yt_brief
from yt_brief import Stop

API = "https://notebook.googleapis.com/v1"
UPLOAD = "https://notebook.googleapis.com/upload/v1"
NOTEBOOK = re.compile(r"notebooks/[A-Za-z0-9_-]+")
MAX_TEXT = 1_000_000  # bytes, the API's limit for inline text
MAX_FILE = 50 * 1024 * 1024
WAIT_SECONDS = 60
HINT = ("Optional. Set NOTEBOOK_GCP_PROJECT_ID in .env and sign in with gcloud "
        "(see README, 'Push to Gemini Notebook').")


def project() -> str:
    value = (os.getenv("NOTEBOOK_GCP_PROJECT_ID") or "").strip()
    return value if re.fullmatch(r"[a-z0-9:.-]{4,63}", value) else ""


def status() -> dict:
    """Whether the button can be offered. Does not fetch a token."""
    ready = bool(project() and (os.getenv("NOTEBOOK_ACCESS_TOKEN") or shutil.which("gcloud")))
    return {"available": ready, "hint": "" if ready else HINT}


def access_token() -> str:
    token = (os.getenv("NOTEBOOK_ACCESS_TOKEN") or "").strip()
    if token:
        return token
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise Stop(HINT, 2, "notebook_setup")
    try:
        done = subprocess.run(
            [gcloud, "auth", "application-default", "print-access-token"],
            capture_output=True, text=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise Stop("gcloud did not respond.", 2, "notebook_setup") from None
    if done.returncode or not done.stdout.strip():  # its output is not shown: it may hold secrets
        raise Stop("gcloud has no usable sign-in. " + HINT, 2, "notebook_setup")
    return done.stdout.strip()


class Notebook:
    def __init__(self, transport=None, sleep=time.sleep):
        if not project():
            raise Stop(HINT, 2, "notebook_setup")
        self.token = access_token()
        self.sleep = sleep
        self.http = httpx.Client(
            transport=transport, timeout=120,
            headers={"Authorization": f"Bearer {self.token}", "x-goog-user-project": project()})

    def request(self, method: str, url: str, **kwargs) -> dict:
        try:
            response = self.http.request(method, url, **kwargs)
        except httpx.HTTPError as error:
            raise Stop(f"Notebook API is unreachable ({type(error).__name__}).") from None
        if response.status_code >= 400:
            try:
                detail = str(response.json()["error"]["message"])
            except (ValueError, KeyError, TypeError):
                detail = "no details"
            detail = detail.replace(self.token, "***")[:300]
            hint = {401: " The token expired or lacks the notebook scope: sign in again.",
                    403: " Check the scope, the project and that this is a personal Google account.",
                    404: " Sign in at notebook.google.com once with this account."}
            raise Stop(f"Notebook API error {response.status_code}: {detail}"
                       f"{hint.get(response.status_code, '')}")
        return response.json()

    def notebooks(self) -> list[dict]:
        data = self.request("GET", f"{API}/notebooks", params={"pageSize": 100})
        return [{"name": n["name"], "title": n.get("displayName") or n["name"]}
                for n in data.get("notebooks", [])]

    def create(self, title: str) -> str:
        title = " ".join(title.split())[:500]
        if not title:
            raise Stop("Give the new notebook a title.", 2)
        return checked(self.request("POST", f"{API}/notebooks", json={"display_name": title})["name"])

    def add_url(self, notebook: str, url: str) -> dict:
        parts = urlsplit(url.strip())
        if parts.scheme != "https" or not parts.netloc or parts.username:
            raise Stop("Only public https:// URLs can be pushed.", 2)
        try:  # YouTube links are sent in their plain watch form
            url = f"https://www.youtube.com/watch?v={yt_brief.extract_video_id(url)}"
        except Stop:
            url = url.strip()
        return self.wait(self.request(
            "POST", f"{API}/{checked(notebook)}/sources", json={"web_content": {"url": url}}))

    def add_markdown(self, notebook: str, title: str, text: str) -> dict:
        if not text.strip() or len(text.encode()) > MAX_TEXT:
            raise Stop("The text is empty or over 1 MB.", 2)
        return self.wait(self.request("POST", f"{API}/{checked(notebook)}/sources", json={
            "display_name": title[:500], "mime_type": "text/markdown",
            "text_content": {"content": text}}))

    def add_file(self, notebook: str, title: str, mime_type: str, data: bytes) -> dict:
        if len(data) > MAX_FILE:
            raise Stop("The file is over 50 MB.", 2)
        boundary = secrets.token_hex(16)
        meta = json.dumps({"source": {"displayName": title[:500]}}).encode()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
                + meta + f"\r\n--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode()
                + data + f"\r\n--{boundary}--\r\n".encode())
        result = self.request(
            "POST", f"{UPLOAD}/{checked(notebook)}/sources:upload", params={"uploadType": "multipart"},
            content=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        return self.wait(result["source"])

    def wait(self, source: dict) -> dict:
        name, waited = source.get("name", ""), 0
        if not re.fullmatch(r"notebooks/[A-Za-z0-9_-]+/sources/[A-Za-z0-9_-]+", name):
            raise Stop("Notebook API returned an unexpected source name.")
        while source.get("state") not in ("ACTIVE", "FAILED") and waited < WAIT_SECONDS:
            self.sleep(2)
            waited += 2
            source = self.request("GET", f"{API}/{name}")
        if source.get("state") == "FAILED":
            reason = (source.get("error") or {}).get("message", "no reason given")
            raise Stop(f"Notebook could not process the source: {reason}")
        return {"name": name, "state": source.get("state", "PROCESSING")}


def checked(notebook: str) -> str:
    """Notebook names go into URL paths, so only the documented shape is accepted."""
    if not NOTEBOOK.fullmatch(notebook):
        raise Stop("Invalid notebook name.", 2)
    return notebook
