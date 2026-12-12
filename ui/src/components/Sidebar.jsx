import { useRef } from "react";

export default function Sidebar({ notes, total, query, setQuery, currentId, onOpen, onNew, onUpload, onLoadMore, loadingMore }) {
  const fileRef = useRef(null);

  return (
    <aside className="sidebar">
      <div className="search-row">
        <input
          placeholder="Search titles…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <button className="icon-btn" title="New note" onClick={onNew}>+</button>
      </div>
      <ul className="note-list">
        {notes.length === 0 && <li className="empty-list">No notes</li>}
        {notes.map((n) => (
          <li
            key={n.id}
            className={`note-item ${n.id === currentId ? "active" : ""}`}
            onClick={() => onOpen(n.id)}
          >
            <div className="t">{n.title}</div>
            <div className="m">{n.author_id} · v{n.version} · {n.size_bytes}B</div>
          </li>
        ))}
      </ul>
      {notes.length < total && (
        <button className="ghost load-more" onClick={onLoadMore} disabled={loadingMore}>
          {loadingMore ? "Loading…" : `Load more (${notes.length} of ${total})`}
        </button>
      )}
      <div className="search-row">
        <button className="ghost" style={{ flex: 1 }} onClick={() => fileRef.current.click()}>
          ⭱ Upload file…
        </button>
        <input
          ref={fileRef}
          type="file"
          hidden
          onChange={(e) => {
            if (e.target.files[0]) onUpload(e.target.files[0]);
            e.target.value = "";
          }}
        />
      </div>
    </aside>
  );
}
