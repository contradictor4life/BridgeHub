"use strict";
// Uses $, api, post, tab, status and ERROR_TITLES from app.js.
let current = null; // the open thread

function chatStatus(text, isError) {
  $("chat-status").textContent = text;
  $("chat-status").className = isError ? "error" : "";
}

function fail(problem) {
  const title = ERROR_TITLES[problem.kind];
  chatStatus(title ? `${title} Details: ${problem.message}` : problem.message, true);
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, action) {
  const node = element("button", label);
  node.type = "button";
  node.addEventListener("click", () => Promise.resolve(action(node)).catch(fail));
  return node;
}

const change = (method, path, body) => api(path, {
  method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body),
});

async function loadThreads() {
  const chats = await api("/api/chats");
  $("threads").replaceChildren(...chats.map((chat) => {
    const open = button(chat.title, async () => {
      render(await api(`/api/chats/${chat.id}`));
      drawer(false);
      if (current.pending) await follow();
    });
    open.setAttribute("aria-current", String(current?.id === chat.id));
    const item = element("li");
    item.append(open);
    return item;
  }));
}

function drawer(open) {
  $("drawer").classList.toggle("open", open);
  $("drawer-toggle").setAttribute("aria-expanded", String(open));
}

async function remember(suggestion) {
  // The user sees and can edit the exact line before it is written.
  const text = prompt("Add this line to memory.md?", suggestion.replace(/\s+/g, " ").trim().slice(0, 500));
  if (!text) return;
  const data = await post("/api/memory", { text });
  chatStatus(`Saved to memory.md: ${data.added}`);
}

function webUrl(url) {
  try {
    return ["http:", "https:"].includes(new URL(url).protocol);
  } catch {
    return false;
  }
}

function link(url, text) {
  const node = element("a", text);
  node.href = url;
  node.target = "_blank";
  node.rel = "noopener noreferrer";
  return node;
}

// Titles, URLs and queries come from the web: they are only ever set as text.
function webDetails(found) {
  const box = element("div", "", "web");
  if (found.used.length) {
    const names = found.used.map((kind) => (kind === "search" ? "web search" : "URL context"));
    box.append(element("p", `Used ${names.join(" + ")}`, "badge"));
  }
  const list = element("ul");
  for (const source of found.sources.filter((s) => webUrl(s.url))) {
    const item = element("li");
    item.append(link(source.url, source.title));
    list.append(item);
  }
  if (list.children.length) box.append(element("p", "Sources", "meta"), list);
  if (found.queries.length) {
    const searches = element("p", "Searched: ", "meta");
    for (const query of found.queries) {
      searches.append(link(`https://www.google.com/search?q=${encodeURIComponent(query)}`, query), " ");
    }
    box.append(searches);
  }
  for (const failure of found.failed) {
    box.append(element("p", `Not fetched: ${failure.url} (${failure.reason})`, "warn"));
  }
  return box;
}

function bubble(message) {
  const box = element("div", "", `message ${message.role}`);
  const label = message.role === "user" ? "You" : message.model;
  box.append(element("p", [label, message.files.join(", "), message.video_url].filter(Boolean).join(" · "), "meta"));
  const body = element("div", "", "markdown");
  body.innerHTML = message.html; // escaped by the server (render.py)
  box.append(body);
  if (message.grounding) box.append(webDetails(message.grounding));
  if (message.total_tokens != null) {
    const count = (n) => (n ?? 0).toLocaleString();
    box.append(element("p", `input ${count(message.input_tokens)} · output ${count(message.output_tokens)} · `
      + `thought ${count(message.thought_tokens)} · total ${count(message.total_tokens)}`, "meta"));
  }
  box.append(button("Remember this", () => {
    const selected = String(window.getSelection());
    return remember(selected && box.contains(window.getSelection().anchorNode) ? selected : message.text);
  }));
  return box;
}

function render(thread) {
  current = thread;
  $("chat-title").textContent = thread.title;
  $("thread-actions").hidden = false;
  $("seed").hidden = !thread.seed_html;
  $("seed").querySelector(".markdown").innerHTML = thread.seed_html; // escaped by the server
  $("messages").replaceChildren(...thread.messages.map(bubble));
  $("attachments").replaceChildren(...thread.attachments.map((file) => {
    const item = element("li", `${file.name} (${Math.ceil(file.size / 1024)} KB, sent when you press Send) `);
    item.append(button("Remove", async () => {
      await change("DELETE", `/api/chats/${thread.id}/files/${file.id}`);
      render(await api(`/api/chats/${thread.id}`));
    }));
    return item;
  }));
  $("tokens").textContent = thread.context_tokens
    ? `Thread context about ${thread.context_tokens.toLocaleString()} tokens`
      + (thread.near_limit ? ". Close to the 1M window: start a new chat." : "")
    : "";
  $("tokens").className = thread.near_limit ? "hint warn" : "hint";
  loadThreads().catch(fail);
}

async function newChat(body) {
  render(await post("/api/chats", body));
  chatStatus("");
  drawer(false);
}

async function discuss(videoId) {
  try {
    await tab("chat");
    await newChat({ video_id: videoId });
    $("text").focus();
  } catch (problem) {
    fail(problem);
  }
}

// A turn with a video runs in the background; checking it costs no quota.
async function follow() {
  const id = current.id;
  const started = Date.now();
  $("send").disabled = true;
  try {
    while (current.id === id && current.pending) {
      chatStatus(`Video still processing… ${Math.round((Date.now() - started) / 1000)}s`);
      if (Date.now() - started > MAX_WAIT_MS) {
        chatStatus("Still running. Open this chat later to check again.");
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 5000));
      const thread = await post(`/api/chats/${id}/resume`);
      if (current.id === id) render(thread);
    }
    if (current.id === id) chatStatus("");
  } finally {
    $("send").disabled = false;
  }
}

async function sendTurn(event) {
  event.preventDefault();
  const text = $("text").value.trim();
  if (!text) return;
  const body = {
    text, model: $("model").value, thinking: $("chat-thinking").value, skill: $("skill").value,
    include_agents: $("chat-agents").checked, include_memory: $("chat-memory").checked,
    video_url: $("video").value.trim(), read_urls: $("chat-urls").checked, search: $("chat-search").checked,
  };
  $("send").disabled = true;
  try {
    if (!current) await newChat({});
    const path = `/api/chats/${current.id}/messages`;
    chatStatus("Waiting for the reply…");
    let thread;
    try {
      thread = await post(path, body);
    } catch (problem) {
      if (problem.kind !== "expired" || !confirm(`${problem.message}\n\nUpload again from the local copy and send?`)) throw problem;
      thread = await post(path, { ...body, reupload: true });
    }
    $("text").value = "";
    $("video").value = "";
    chatStatus("");
    render(thread);
    if (thread.pending) await follow();
  } catch (problem) {
    fail(problem);
  } finally {
    $("send").disabled = false;
  }
}

async function attach() {
  const files = [...$("file").files];
  $("file").value = "";
  try {
    if (files.length && !current) await newChat({});
    for (const file of files) {
      chatStatus(`Adding ${file.name}…`);
      await api(`/api/chats/${current.id}/files?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
    }
    if (files.length) {
      render(await api(`/api/chats/${current.id}`));
      chatStatus("");
    }
  } catch (problem) {
    fail(problem);
  }
}

const on = (id, action) => $(id).addEventListener("click", () => Promise.resolve(action()).catch(fail));
on("drawer-toggle", () => drawer(!$("drawer").classList.contains("open")));
on("new-chat", () => newChat({}));
on("attach", () => $("file").click());
on("remember", () => remember($("text").value));
on("rename", async () => {
  const title = prompt("Chat title", current.title);
  if (title) render(await change("PATCH", `/api/chats/${current.id}`, { title }));
});
on("delete", async () => {
  if (!confirm(`Delete "${current.title}" and its attachments?`)) return;
  await change("DELETE", `/api/chats/${current.id}`);
  current = null;
  $("chat-title").textContent = "";
  $("thread-actions").hidden = $("seed").hidden = true;
  $("messages").replaceChildren();
  $("attachments").replaceChildren();
  $("tokens").textContent = "";
  await loadThreads();
});
on("export", async () => {
  const data = await api(`/api/chats/${current.id}/export`);
  await navigator.clipboard.writeText(data.markdown);
  chatStatus("Handoff copied.");
});
on("save-export", async () => {
  const data = await post(`/api/chats/${current.id}/export`);
  chatStatus(`Saved to ${data.path}`);
});
$("composer").addEventListener("submit", sendTurn);
const privacyHint = () => {
  $("web-private").hidden = !(($("chat-urls").checked || $("chat-search").checked) && ($("chat-agents").checked || $("chat-memory").checked));
};
for (const id of ["chat-urls", "chat-search", "chat-agents", "chat-memory"]) $(id).addEventListener("change", privacyHint);
$("file").addEventListener("change", attach);

document.body.classList.add("wide");
api("/api/chat/config").then((config) => {
  $("model").replaceChildren(...config.models.map((name) => new Option(name, name)));
  $("skill").append(...config.skills.map((name) => new Option(name, name)));
  return loadThreads();
}).catch(fail);
