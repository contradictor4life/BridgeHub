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

## Quota behavior

Per-minute and 503 errors are retried after 2, 4, 8 and 16 seconds. A daily quota error moves to
the next model in `GEMINI_FALLBACK_MODELS` at once. Daily quotas reset at 00:00 Pacific Time.
Exit codes: 0 ok, 1 error, 2 refused or bad input, 3 daily quota exhausted.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Phase 2 Roadmap (ideas only)

- Streamlit UI
- ИКИ PDF search with Gemini File Search
- Optional free overflow APIs (OpenRouter, Cloudflare, Groq)
- Optional private lane with local Ollama and Gemma 4
- Official write-only `notebook.googleapis.com` push
