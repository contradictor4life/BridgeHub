"use strict";
// Uses $, api, post, tab from app.js and element, button, change from chat.js.
let notebookReady = false;
let pushTarget = null;
let cited = null;

function studyStatus(text, isError) {
  $("study-status").textContent = text;
  $("study-status").className = isError ? "error" : "";
}

const studyFail = (problem) => studyStatus(problem.message, true);

async function loadDocuments() {
  try {
    const documents = await api("/api/study/documents");
    const items = documents.map((doc) => {
      const item = element("li");
      item.append(element("span", `${doc.filename} · ${[doc.category, doc.subject].filter(Boolean).join(" · ")}`
        + (doc.state === "STATE_ACTIVE" ? "" : ` · ${doc.state.replace("STATE_", "")}`)));
      const actions = element("div", "", "actions");
      if (doc.local_copy) actions.append(pushButton(() => ({ kind: "doc", ref: doc.id }), doc.filename));
      actions.append(button("Delete", async () => {
        if (!confirm(`Delete "${doc.filename}" from the File Search store?`)) return;
        await change("DELETE", `/api/study/documents/${encodeURIComponent(doc.id)}`);
        await loadDocuments();
      }));
      item.append(actions);
      return item;
    });
    $("documents").replaceChildren(...(items.length ? items : [element("li", "Nothing indexed yet.")]));
  } catch (problem) {
    studyFail(problem);
  }
}

async function addDocument(event) {
  event.preventDefault();
  const file = $("study-file").files[0];
  if (!file) return;
  const query = new URLSearchParams({ name: file.name, category: $("category").value, subject: $("subject").value.trim() });
  $("index").disabled = true;
  studyStatus(`Uploading and indexing ${file.name}…`);
  try {
    await api(`/api/study/documents?${query}`, { method: "POST", body: file });
    $("study-file").value = "";
    studyStatus(`Indexed ${file.name}.`);
    await loadDocuments();
  } catch (problem) {
    studyFail(problem);
  } finally {
    $("index").disabled = false;
  }
}

async function askStudy(event) {
  event.preventDefault();
  $("ask").disabled = true;
  $("answer").hidden = true;
  studyStatus("Searching the library…");
  try {
    cited = await post("/api/study/ask", {
      question: $("question").value, model: $("study-model").value,
      category: $("filter-category").value, subject: $("filter-subject").value.trim(),
    });
    studyStatus(`${cited.model} · ${(cited.total_tokens ?? 0).toLocaleString()} tokens`);
    $("answer-body").innerHTML = cited.html; // escaped by the server (render.py)
    $("sources").replaceChildren(...cited.sources.map((source) => {
      const item = element("li", source.filename + (source.page ? `, page ${source.page}` : ""));
      item.append(element("pre", source.snippet));
      return item;
    }));
    $("no-sources").hidden = cited.sources.length > 0;
    $("answer").hidden = false;
  } catch (problem) {
    const title = ERROR_TITLES[problem.kind];
    studyStatus(title ? `${title} Details: ${problem.message}` : problem.message, true);
  } finally {
    $("ask").disabled = false;
  }
}

// --- Notebook push (optional) ------------------------------------------

function pushButton(target, label) {
  const node = button("Push to Gemini Notebook", () => openPush(target(), label));
  node.classList.add("push");
  setPushState(node);
  return node;
}

function setPushState(node) {
  node.disabled = !notebookReady;
  node.title = notebookReady ? "Push-only: then use Audio Overview or Flashcards on your phone." : $("push-hint").textContent;
}

async function openPush(target, label) {
  pushTarget = target;
  $("push-label").textContent = label;
  $("push-status").textContent = "Loading notebooks…";
  $("push-new").value = "";
  $("push-dialog").showModal();
  try {
    const notebooks = await api("/api/notebook/notebooks");
    $("push-notebook").replaceChildren(new Option("New notebook…", ""), ...notebooks.map((n) => new Option(n.title, n.name)));
    $("push-status").textContent = "";
  } catch (problem) {
    $("push-status").textContent = problem.message;
  }
}

async function doPush(event) {
  event.preventDefault();
  $("push-go").disabled = true;
  $("push-status").textContent = "Pushing…";
  try {
    const data = await post("/api/notebook/push", { ...pushTarget, notebook: $("push-notebook").value, new_title: $("push-new").value });
    const waiting = data.sources.filter((s) => s.state !== "ACTIVE").length;
    $("push-status").textContent = waiting ? `Sent. ${waiting} source(s) still processing.` : "Done. All sources are active.";
  } catch (problem) {
    $("push-status").textContent = problem.message;
  } finally {
    $("push-go").disabled = false;
  }
}

$("study-form").addEventListener("submit", addDocument);
$("ask-form").addEventListener("submit", askStudy);
$("push-form").addEventListener("submit", doPush);
$("push-close").addEventListener("click", () => $("push-dialog").close());
$("tab-study").addEventListener("click", async () => { await tab("study"); await loadDocuments(); });
$("copy-cited").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(cited.handoff);
    studyStatus("Cited answer copied.");
  } catch {
    studyStatus("Copy failed.", true);
  }
});
$("answer-actions").append(pushButton(() => ({ kind: "text", title: "Cited answer", text: cited.handoff }), "Cited answer"));
$("url-push").append(pushButton(() => ({ kind: "url", ref: $("push-url").value.trim() }), "Web or YouTube URL"));
$("thread-actions").append(pushButton(() => ({ kind: "chat", ref: String(current.id) }), "Chat handoff"));

api("/api/study/config").then((config) => {
  $("study-model").replaceChildren(...config.models.map((name) => new Option(name, name)));
  for (const name of config.categories) {
    $("category").append(new Option(name, name));
    $("filter-category").append(new Option(name, name));
  }
}).catch(studyFail);
api("/api/notebook/status").then((state) => {
  notebookReady = state.available;
  if (state.hint) $("push-hint").textContent = state.hint;
  document.querySelectorAll(".push").forEach(setPushState);
}).catch(studyFail);
