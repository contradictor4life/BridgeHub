"use strict";
const $ = (id) => document.getElementById(id);
let notes = [];
const MAX_WAIT_MS = 30 * 60 * 1000;

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw { kind: "offline", message: "The server is not responding. Start BridgeHub again." };
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw { kind: data.kind || "error", message: data.message || data.detail || `Error ${response.status}` };
  }
  return data;
}

function post(path, body) {
  return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
}

const ERROR_TITLES = {
  daily_quota: "Daily quota (RPD) used up. It resets at 00:00 Pacific Time.",
  rate_limit: "Rate limit (RPM): wait a minute, then try again.",
  overloaded: "Gemini is overloaded (503). Try again later.",
};

function status(text, isError) {
  $("status").textContent = text;
  $("status").className = isError ? "error" : "";
}

function describe(note) {
  const parts = [note.video_id, note.model, note.res && `res=${note.res}`, note.mode,
    note.total_tokens != null && `${note.total_tokens.toLocaleString()} tokens`, note.created];
  return parts.filter(Boolean).join(" · ");
}

function show(container, note) {
  container.replaceChildren($("note-template").content.cloneNode(true));
  container.querySelector(".meta").textContent = describe(note);
  // The only innerHTML in this app: the server escapes all note text (see render.py).
  container.querySelector(".markdown").innerHTML = note.html;
  const copy = container.querySelector(".copy");
  if (!note.has_handoff) copy.textContent = "Copy whole note";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(note.handoff);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Copy failed";
    }
  });
  container.querySelector(".discuss").addEventListener("click", () => discuss(note.video_id));
  container.querySelector(".discuss").after(pushButton(() => ({ kind: "note", ref: note.video_id }), `Video note ${note.video_id}`));
  container.hidden = false;
}

async function submit(event) {
  event.preventDefault();
  const body = {
    url: $("url").value.trim(), res: $("res").value, mode: $("mode").value, thinking: $("thinking").value,
    force: $("force").checked, include_agents: $("agents").checked, include_memory: $("memory").checked,
  };
  const started = Date.now();
  const tick = () => status(`Working… ${Math.round((Date.now() - started) / 1000)}s (long videos can take minutes)`);
  $("submit").disabled = true;
  $("result").hidden = true;
  tick();
  const timer = setInterval(tick, 1000);
  try {
    let data;
    try {
      data = await post("/api/brief", body);
    } catch (problem) {
      if (problem.kind !== "confirm_overwrite") throw problem;
      if (!confirm(`${problem.message}\n\nOverwrite it? This uses quota.`)) {
        status("Kept the saved note.");
        return;
      }
      data = await post("/api/brief", { ...body, confirm_overwrite: true });
    }
    // Each follow-up resumes the same job (force off), so it spends no extra quota.
    while (data.kind === "pending") {
      if (Date.now() - started > MAX_WAIT_MS) {
        status("Still running after 30 minutes. Submit the same URL later to resume; no new request is made.", true);
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 5000));
      data = await post("/api/brief", { ...body, force: false });
    }
    clearInterval(timer);
    const tokens = data.total_tokens != null ? `${data.total_tokens.toLocaleString()} tokens` : "token count unknown";
    status(data.cached
      ? `Loaded the saved note (res=${data.res || "?"}). No API call. Tick force to re-analyze.`
      : `Done: ${tokens}.${data.total_tokens >= 800000 ? " Close to the 1M-token window." : ""}`);
    show($("result"), data);
    $("force").checked = false;
  } catch (problem) {
    const title = ERROR_TITLES[problem.kind];
    status(title ? `${title} Details: ${problem.message}` : problem.message, true);
  } finally {
    clearInterval(timer);
    $("submit").disabled = false;
  }
}

function listNotes() {
  const wanted = $("search").value.toLowerCase();
  const items = notes
    .filter((n) => `${describe(n)} ${n.goal || ""}`.toLowerCase().includes(wanted))
    .map((n) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = n.goal || n.video_id;
      const small = document.createElement("small");
      small.textContent = describe(n);
      button.append(small);
      button.addEventListener("click", async () => {
        try {
          show($("note"), await api(`/api/notes/${encodeURIComponent(n.video_id)}`));
          $("note").scrollIntoView({ behavior: "smooth" });
        } catch (problem) {
          $("note").textContent = problem.message;
          $("note").hidden = false;
        }
      });
      const item = document.createElement("li");
      item.append(button);
      return item;
    });
  if (!items.length) {
    const empty = document.createElement("li");
    empty.textContent = notes.length ? "No notes match." : "No saved notes yet.";
    items.push(empty);
  }
  $("notes").replaceChildren(...items);
}

async function tab(name) {
  document.body.classList.toggle("wide", name === "chat");
  for (const other of ["chat", "new", "library", "study"]) {
    $(`view-${other}`).hidden = other !== name;
    $(`tab-${other}`).setAttribute("aria-selected", String(other === name));
  }
  if (name === "library") {
    try {
      notes = await api("/api/notes");
      listNotes();
    } catch (problem) {
      $("notes").textContent = problem.message;
    }
  }
}

$("form").addEventListener("submit", submit);
$("res").addEventListener("change", () => { $("high-note").hidden = $("res").value !== "high"; });
$("search").addEventListener("input", listNotes);
$("tab-chat").addEventListener("click", () => tab("chat"));
$("tab-new").addEventListener("click", () => tab("new"));
$("tab-library").addEventListener("click", () => tab("library"));
$("stop").addEventListener("click", async () => {
  if (!confirm("Stop the BridgeHub server?")) return;
  try {
    await post("/api/shutdown");
    document.querySelector("main").textContent = "Server stopped. Close this window.";
    document.querySelector("nav").hidden = true;
  } catch (problem) {
    status(problem.message, true);
  }
});
api("/api/health").then((health) => {
  if (!health.key_configured) status("GEMINI_API_KEY is not set in .env. Saved notes still open.", true);
}).catch((problem) => status(problem.message, true));
