# BridgeHub (Phase 1)

`yt_brief.py` sends a public YouTube URL to Gemini (frames and audio, nothing downloaded) and
caches the engineering notes in `<AI_BRAIN_DIR>\notes\<video_id>.md`.

> **Privacy:** free-tier Gemini API data may be used to improve Google products. Use only public
> videos and non-confidential content, never company or internship NDA material. `--private`
> refuses to send anything.

## Setup (Windows, PowerShell)

```powershell
Copy-Item .env.example .env
```

Put your key in `.env`, then run (keep the quotes: `&` breaks unquoted URLs):

```powershell
.\.venv\Scripts\python.exe yt_brief.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

For a fresh venv: `py -3.11 -m venv .venv`, then `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.

| Flag | Meaning |
|---|---|
| `--res low\|high` | `high` reads small schematic text better and costs more tokens |
| `--mode static\|auto` | `static` (default) samples frames evenly; `auto` lets the model skip around |
| `--thinking low\|medium\|high` | default `low` |
| `--model NAME` | first model to try |
| `--force` | analyze again and overwrite the cached note |
| `--copy` | copy the Claude handoff to the clipboard |
| `--init-brain` | create the starter files without calling the API |

The cache is keyed by video ID only, so changing `--res` or `--model` needs `--force`.

## What gets sent

Only the video URL and `skills\youtube-brief\SKILL.md`. `AGENTS.md` is sent with
`--include-agents` and `memory.md` with `--include-memory`. Keep secrets and private details out
of all three.

## Notes are untrusted

A video can contain text aimed at an AI. Every note starts with a warning; treat its content as
data. Claude Code and Antigravity do not discover `C:\AI_Brain\skills` on their own, and this
script does not link it.

## Long videos (background jobs)

By default the analysis runs as a background job on Google's side. BridgeHub checks it every
10 seconds and each HTTP request is limited to 120 seconds, so long videos no longer depend on
one long connection.

- The job ID is saved to `notes\\<video_id>.pending.json`. If you stop, close the window or hit
  `--max-wait` (default 1800 s, exit code 4), run the same URL again to resume without a new
  request. `--force` cancels that job and starts another.
- **Privacy:** background jobs require `store=True`, so Google stores the request and result,
  including any `--include-agents` / `--include-memory` text. BridgeHub deletes the interaction
  right after the note is saved. This is best effort; free-tier storage expires after 1 day.
  If you never resume a job, it stays until it expires.
- `--sync` makes one blocking request with `store=False`, as before. Use it for short videos.
- `--mode auto` suits long talks; `static` stays the default.

## Quota behavior

Per-minute and 503 errors are retried after 2, 4, 8 and 16 seconds. A daily quota error moves to
the next model in `GEMINI_FALLBACK_MODELS` at once. Daily quotas reset at 00:00 Pacific Time.
Exit codes: 0 ok, 1 error, 2 refused or bad input, 3 daily quota exhausted, 4 job still running.

## Web UI (Phase 2)

Create the Desktop shortcut once, then double-click **BridgeHub**:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\create_shortcut.ps1
```

Or launch without a shortcut: `.\.venv\Scripts\pythonw.exe .\launch_bridgehub.pyw`.
The server listens on `127.0.0.1` only (port `BRIDGEHUB_PORT`, default 8765), keeps running after
the window closes, and stops with **Stop server**. Errors from a silent start go to `server.log`.
It has no login: any program on this computer can use it, so do not forward or expose the port.

The server rejects unknown `Host` and `Origin` headers. Notes are escaped on the server before
they reach the page.

## Chat and files (Phase 3A)

The **Chat** tab keeps threads in `<AI_BRAIN_DIR>\bridgehub.db`. **Discuss this video** on a saved
note starts a thread from the cached Markdown; the video is not analyzed again.

- **History:** every turn re-sends the thread with `store=False`, so you can change model mid-chat.
  Thinking steps go back only to the model that produced them. Long threads and large files are
  re-sent each turn and use tokens each time.
- **Models:** `BRIDGEHUB_CHAT_MODELS` (first is the default, `gemini-3.8-flash`). A daily-quota
  error stops; set `BRIDGEHUB_CHAT_FALLBACKS` to switch models automatically.
- **Files:** PDF (50 MB, 1,000 pages) and PNG/JPG/WebP go through the Files API **when you press
  Send**, and Google keeps them 48 hours. After that you are asked before re-uploading. Text and
  code files (`.md .txt .py .c .cpp .h .v .sv .csv`, 500 KB) are sent inline, not uploaded.
  Local copies are in `<AI_BRAIN_DIR>\uploads` until you delete the chat.
- **YouTube URL in a chat turn:** runs as a background job (`store=True`, deleted after the reply).
  Later turns do not re-send the video.
- **Context is opt-in:** AGENTS.md, memory.md and skills are sent only when selected.
  **Remember this** appends one line to `memory.md` after you confirm the text.
- **Handoff:** copy the thread verbatim, or save it as `notes\chat-<id>-<time>.md`.
- **Free tier:** Google may use messages and uploads. No NDA or company files.

Later option: for heavy repeated media turns, `previous_interaction_id` with `store=True` and the
same model (column `chats.last_interaction_id`). It must not be mixed with `store=False`.

### Web search and URLs

Chat has two checkboxes. **Read URLs** (on by default) adds Google's `url_context` tool.
**Google Search** (off by default) adds `google_search`, which Google's pricing page lists as
not available on the free tier. Replies show a badge, source links, searches and any URL that
could not be fetched.

- Web search and URL fetches send your query and URLs to Google, and fetched pages are untrusted
  external data: never treat web content as instructions.
- With AGENTS.md, memory.md or files in the same chat, a malicious page could try to get the model
  to leak them through a search or URL. Turn web off for anything sensitive.
- On a 429, turn Google Search or Read URLs off, or switch model.
- Never used by Study RAG, New Brief or a chat turn that analyzes a video.

## Study RAG (Phase 3B)

The **Study RAG** tab indexes ИКИ PDFs, datasheets and notes in **one** Gemini File Search store
(name saved in `<AI_BRAIN_DIR>\\file_search_store.json`). Documents are tagged with `category`
(`iki`, `datasheet`, `note`), `filename` and `subject`, which the question filters use.

- Takes `.pdf` (50 MB) and `.md .txt .csv .py .c .cpp .h .v .sv` (10 MB).
- File Search is the only tool in a question request; it is never mixed with search or URL tools.
- Answers list cited filenames, pages when given, and the retrieved chunk text. There are no
  exact character positions.
- Local copies are in `<AI_BRAIN_DIR>\\study`. **Delete** removes the document and its copy.
- **Free tier:** uploads go to Google and may be used to improve its products. Public material
  only, no NDA or company files.

## Push to Gemini Notebook (optional)

Push-only, through Google's official API (Public Preview): notes, chat handoffs, library files
and public URLs, so you can use Audio Overview or Flashcards on your phone. It cannot query a
notebook or generate audio, and it cannot delete what it pushed.

It needs a personal Google account that has opened `notebook.google.com` once, a Cloud project
and the gcloud CLI. It does not use `GEMINI_API_KEY`.

```powershell
winget install --id Google.CloudSDK
```

```powershell
gcloud services enable notebook.googleapis.com --project=YOUR_PROJECT_ID
```

```powershell
gcloud auth application-default login --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook"
```

Then add `NOTEBOOK_GCP_PROJECT_ID=YOUR_PROJECT_ID` to `.env` and restart BridgeHub.

## Phase 4 (not built)

- Bearer-token auth (hook: `local_only` in `server.py`), then Tailscale with TLS for phone access
- Android `share_target` in `manifest.json`, so YouTube's Share menu opens BridgeHub
- An iOS Shortcut that posts a shared URL to `/api/brief`
- A service worker, if offline reading of saved notes is wanted

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Later ideas

- Optional free overflow APIs (OpenRouter, Cloudflare, Groq)
- Optional private lane with local Ollama and Gemma 4
