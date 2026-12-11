/* bluestaq notes — dependency-free UI.
 * Served as plain files (no build step); point "API" at a running server. */

const $ = (id) => document.getElementById(id);
const state = {
  team: localStorage.getItem("bt_team") || "eng",
  author: localStorage.getItem("bt_author") || "",
  api: localStorage.getItem("bt_api") || "http://localhost:8000",
  notes: [],
  note: null, // {id,title,version,size_bytes,author_id,...}
};

// ---- API client -----------------------------------------------------------

async function api(path, opts = {}) {
  const headers = { "X-Author-Id": state.author, ...(opts.headers || {}) };
  if (opts.json !== undefined) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.json);
  }
  const resp = await fetch(`${state.api}${path}`, { ...opts, headers });
  if (resp.status === 204) return null;
  const body = await resp.json().catch(() => null);
  if (!resp.ok) {
    const err = new Error(body?.detail || `HTTP ${resp.status}`);
    err.status = resp.status;
    err.body = body;
    throw err;
  }
  return body;
}

// ---- rendering ------------------------------------------------------------

function renderList() {
  const ul = $("note-list");
  ul.innerHTML = "";
  for (const n of state.notes) {
    const li = document.createElement("li");
    li.className = n.id === state.note?.id ? "active" : "";
    li.innerHTML = `<span class="t"></span><span class="m"></span>`;
    li.querySelector(".t").textContent = n.title;
    li.querySelector(".m").textContent =
      `${n.author_id} · v${n.version} · ${n.size_bytes}B`;
    li.onclick = () => loadNote(n.id);
    ul.appendChild(li);
  }
}

function showEditor(note, content) {
  $("empty").hidden = true;
  $("editor").hidden = false;
  $("note-title").value = note.title;
  $("note-content").value = content;
  $("note-meta").textContent =
    `v${note.version} · ${note.author_id} · ${note.size_bytes}B · ` +
    `created ${note.created_at} · updated ${note.updated_at}`;
  $("conflict").hidden = true;
}

// ---- actions ---------------------------------------------------------------

async function loadNotes() {
  state.notes = await api(`/teams/${state.team}/notes`);
  renderList();
}

async function loadNote(id) {
  const note = await api(`/teams/${state.team}/notes/${id}`);
  state.note = note;
  showEditor(note, note.content);
  loadVersions().catch(() => {});
  renderList();
}

async function newNote() {
  const title = prompt("Note title:", "untitled");
  if (title === null) return;
  const note = await api(`/teams/${state.team}/notes`, {
    method: "POST",
    json: { title, author_id: state.author },
  });
  await loadNotes();
  await loadNote(note.id);
}

async function saveNote() {
  const n = state.note;
  try {
    await api(`/teams/${state.team}/notes/${n.id}/content`, {
      method: "PUT",
      json: {
        offset: 0,
        data: $("note-content").value,
        expected_version: n.version,
        truncate: true,
      },
    });
    // refresh to get the new version
    await loadNote(n.id);
    await loadNotes();
  } catch (e) {
    if (e.status === 409) $("conflict").hidden = false;
    else alert(e.message);
  }
}

async function renameNote() {
  const title = $("note-title").value;
  try {
    await api(`/teams/${state.team}/notes/${state.note.id}`, {
      method: "PATCH",
      json: { title, expected_version: state.note.version },
    });
    await loadNote(state.note.id);
    await loadNotes();
  } catch (e) {
    if (e.status === 409) $("conflict").hidden = false;
    else alert(e.message);
  }
}

async function loadVersions() {
  const vs = await api(
    `/teams/${state.team}/notes/${state.note.id}/versions`
  );
  const sel = $("revert-target");
  sel.innerHTML = "";
  for (const v of vs.versions) {
    const opt = document.createElement("option");
    opt.value = v;
    opt.textContent = `v${v}`;
    sel.appendChild(opt);
  }
  sel.value = vs.versions[vs.versions.length - 1] ?? "";
}

async function revertNote() {
  const target = Number($("revert-target").value);
  try {
    await api(`/teams/${state.team}/notes/${state.note.id}/revert`, {
      method: "POST",
      json: { target_version: target, expected_version: state.note.version },
    });
    await loadNote(state.note.id);
    await loadNotes();
  } catch (e) {
    if (e.status === 409) $("conflict").hidden = false;
    else alert(e.message);
  }
}

async function deleteNote() {
  if (!confirm(`Delete "${state.note.title}"?`)) return;
  try {
    await api(
      `/teams/${state.team}/notes/${state.note.id}?version=${state.note.version}`,
      { method: "DELETE" }
    );
    state.note = null;
    $("editor").hidden = true;
    $("empty").hidden = false;
    await loadNotes();
  } catch (e) {
    alert(e.message);
  }
}

async function uploadFile(file) {
  const fd = new FormData();
  fd.append("file", file);
  const note = await api(`/teams/${state.team}/notes/upload`, {
    method: "POST",
    headers: { "X-Author-Id": state.author },
    body: fd,
  });
  await loadNotes();
  await loadNote(note.id);
}

// ---- API reference panel ---------------------------------------------------

const API_DOCS = [
  ["GET", "/health"],
  ["POST", "/teams/{t}/notes", '{"title","author_id"} → 201 note'],
  ["POST", "/teams/{t}/notes/upload", "multipart file → 201 note"],
  ["GET", "/teams/{t}/notes?q=", "list (title/author search)"],
  ["GET", "/teams/{t}/notes/{id}", "metadata + content (JSON)"],
  ["GET", "/teams/{t}/notes/{id}?offset&length", "chunked read"],
  ["GET", "/teams/{t}/notes/{id}?raw=1", "octet-stream bytes"],
  ["PUT", "/teams/{t}/notes/{id}/content", "{offset,data,expected_version,truncate?} or octet-stream"],
  ["PATCH", "/teams/{t}/notes/{id}", '{"title","expected_version"}'],
  ["GET", "/teams/{t}/notes/{id}/versions", "content version history"],
  ["POST", "/teams/{t}/notes/{id}/revert", '{"target_version","expected_version"}'],
  ["DELETE", "/teams/{t}/notes/{id}?version=", "author or admin"],
  ["PUT/GET/DELETE", "/teams/{t}/members/{m}", "admin: roles viewer|editor|admin"],
];

function renderApiDocs() {
  const el = $("api-docs");
  for (const [method, path, desc] of API_DOCS) {
    const d = document.createElement("div");
    d.className = "api-item";
    d.innerHTML = `<code class="m">${method}</code> <code>${path}</code>` +
      (desc ? `<div class="hint">${desc}</div>` : "");
    el.appendChild(d);
  }
}

// ---- wiring -----------------------------------------------------------------

function applyIdentity() {
  state.api = $("api-base").value.replace(/\/+$/, "");
  state.team = $("team").value;
  state.author = $("author").value;
  localStorage.setItem("bt_api", state.api);
  localStorage.setItem("bt_team", state.team);
  localStorage.setItem("bt_author", state.author);
  loadNotes().catch((e) => alert(`${e.status || ""} ${e.message}`));
}

$("apply-identity").onclick = applyIdentity;
$("new-note").onclick = () => newNote().catch((e) => alert(e.message));
$("save").onclick = () => saveNote();
$("rename").onclick = () => renameNote().catch((e) => alert(e.message));
$("delete").onclick = () => deleteNote();
$("revert").onclick = () => revertNote().catch((e) => alert(e.message));
$("reload-note").onclick = (e) => {
  e.preventDefault();
  loadNote(state.note.id).then(loadNotes);
};
$("upload-btn").onclick = () => $("upload-file").click();
$("upload-file").onchange = (e) => {
  if (e.target.files[0]) uploadFile(e.target.files[0]).catch((err) => alert(err.message));
  e.target.value = "";
};
$("api-base").value = state.api;
$("team").value = state.team;
$("author").value = state.author;
renderApiDocs();
loadNotes().catch(() => {});
