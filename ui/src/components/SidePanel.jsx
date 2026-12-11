import { useState } from "react";

const API_DOCS = [
  { m: "GET", p: "/health", d: "liveness" },
  { m: "POST", p: "/teams/{t}/notes", d: '{"title","content"?} → 201' },
  { m: "POST", p: "/teams/{t}/notes/upload", d: "multipart file → 201" },
  { m: "GET", p: "/teams/{t}/notes?q=", d: "list + title/author search" },
  { m: "GET", p: "/teams/{t}/notes/{id}", d: "metadata + content" },
  { m: "GET", p: "/teams/{t}/notes/{id}?offset&length", d: "chunked read" },
  { m: "GET", p: "/teams/{t}/notes/{id}?raw=1", d: "octet-stream bytes" },
  { m: "PUT", p: "/teams/{t}/notes/{id}/content", d: "{offset,data,expected_version,truncate?} | octet-stream" },
  { m: "PATCH", p: "/teams/{t}/notes/{id}", d: '{"title","expected_version"}' },
  { m: "GET", p: "/teams/{t}/notes/{id}/versions", d: "content version history" },
  { m: "POST", p: "/teams/{t}/notes/{id}/revert", d: '{"target_version","expected_version"}' },
  { m: "DELETE", p: "/teams/{t}/notes/{id}?version=", d: "author or admin" },
  { m: "PUT", p: "/teams/{t}/members/{m}", d: 'admin: {"role":"viewer|editor|admin"}' },
  { m: "GET", p: "/teams/{t}/members", d: "admin: list members" },
  { m: "DELETE", p: "/teams/{t}/members/{m}", d: "admin: remove member" },
];

export default function SidePanel({ members, me, onMemberAdd, onMemberRemove }) {
  return (
    <aside className="apidocs">
      <h3>API reference</h3>
      {API_DOCS.map((e) => (
        <div className="api-item" key={e.m + e.p}>
          <div className="route"><span className="method">{e.m}</span> {e.p}</div>
          <div className="desc">{e.d}</div>
        </div>
      ))}

      <h3 style={{ marginTop: 22 }}>Members</h3>
      {members.map((m) => (
        <div className="member-row" key={m.member_id}>
          <span className="who">{m.member_id}</span>
          <span className="role">{m.role}</span>
          {m.member_id !== me && (
            <button className="ghost" style={{ padding: "2px 6px" }} onClick={() => onMemberRemove(m.member_id)}>✕</button>
          )}
        </div>
      ))}
      {members.length === 0 && <div className="desc">Admin only — sign in as a team admin.</div>}
      <MemberAdd onAdd={onMemberAdd} />
    </aside>
  );
}

function MemberAdd({ onAdd }) {
  const [id, setId] = useState("");
  const [role, setRole] = useState("editor");
  return (
    <div className="member-add">
      <input placeholder="member id" value={id} onChange={(e) => setId(e.target.value)} />
      <select value={role} onChange={(e) => setRole(e.target.value)}>
        <option>viewer</option><option>editor</option><option>admin</option>
      </select>
      <button disabled={!id.trim()} onClick={() => { onAdd(id.trim(), role); setId(""); }}>Add</button>
    </div>
  );
}

