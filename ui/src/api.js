// Thin typed-ish API client. Every request carries X-Author-Id; the base
// URL / team / member live in localStorage so the UI survives reloads.

const store = {
  // API base is fixed at build time via VITE_API_URL (default :8000);
  // team/member are user-facing identity, persisted across reloads.
  api: import.meta.env.VITE_API_URL || "http://localhost:8000",
  get team() { return localStorage.getItem("bt_team") || "eng"; },
  set team(v) { localStorage.setItem("bt_team", v); },
  // Defaults to the seeded demo admin so the UI works on first load
  // with zero setup; change Member + Apply to switch identity.
  get author() { return localStorage.getItem("bt_author") || "alice"; },
  set author(v) { localStorage.setItem("bt_author", v); },
};

export class ApiError extends Error {
  constructor(status, body) {
    const detail = body?.detail;
    super(typeof detail === "string" ? detail : JSON.stringify(detail ?? `HTTP ${status}`));
    this.status = status;
    this.body = body;
  }
}

async function request(method, path, { json, body, headers, full } = {}) {
  const h = { "X-Author-Id": store.author, ...(headers || {}) };
  let payload = body;
  if (json !== undefined) {
    h["Content-Type"] = "application/json";
    payload = JSON.stringify(json);
  }
  const resp = await fetch(`${store.api}${path}`, { method, headers: h, body: payload });
  if (resp.status === 204) return full ? { data: null, headers: resp.headers } : null;
  const data = await resp.json().catch(() => null);
  if (!resp.ok) throw new ApiError(resp.status, data);
  return full ? { data, headers: resp.headers } : data;
}

const team = () => `/teams/${store.team}`;

export const api = {
  store,
  listNotes: async (q = "", { limit = 50, offset = 0 } = {}) => {
    const params = new URLSearchParams({ limit, offset });
    if (q) params.set("q", q);
    const { data, headers } = await request(
      "GET", `${team()}/notes?${params}`, { full: true }
    );
    return { items: data, total: Number(headers.get("x-total-count") ?? data.length) };
  },
  getNote: (id) => request("GET", `${team()}/notes/${id}`),
  createNote: (title) => request("POST", `${team()}/notes`, { json: { title } }),
  uploadNote: (file) => {
    const fd = new FormData();
    fd.append("title", file.name); // endpoint requires an explicit title
    fd.append("file", file);
    return request("POST", `${team()}/notes/upload`, { body: fd });
  },
  saveContent: (id, content, expectedVersion) =>
    request("PUT", `${team()}/notes/${id}/content`, {
      json: { offset: 0, data: content, expected_version: expectedVersion, truncate: true },
    }),
  renameNote: (id, title, expectedVersion) =>
    request("PATCH", `${team()}/notes/${id}`, { json: { title, expected_version: expectedVersion } }),
  versions: (id) => request("GET", `${team()}/notes/${id}/versions`),
  versionContent: (id, v) =>
    request("GET", `${team()}/notes/${id}/versions/${v}/content`),
  revert: (id, targetVersion, expectedVersion) =>
    request("POST", `${team()}/notes/${id}/revert`, {
      json: { target_version: targetVersion, expected_version: expectedVersion },
    }),
  deleteNote: (id, version) =>
    request("DELETE", `${team()}/notes/${id}?version=${version}`),
  listMembers: () => request("GET", `${team()}/members`),
  upsertMember: (member, role) =>
    request("PUT", `${team()}/members/${member}`, { json: { role } }),
  removeMember: (member) => request("DELETE", `${team()}/members/${member}`),
};
