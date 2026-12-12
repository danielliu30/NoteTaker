import { useEffect, useState } from "react";

export default function Editor({ note, versions, conflict, onConflictReload, onSave, onRename, onRevert, onPreview, onDelete }) {
  const [title, setTitle] = useState(note.title);
  const [content, setContent] = useState(note.content ?? "");
  const [revertTarget, setRevertTarget] = useState("");
  const [dirty, setDirty] = useState(false);

  // Reset local draft whenever a different note (or new version of same
  // note after reload) arrives.
  useEffect(() => {
    setTitle(note.title);
    setContent(note.content ?? "");
    setDirty(false);
  }, [note.id, note.version]); // eslint-disable-line

  useEffect(() => {
    if (versions.length) setRevertTarget(String(versions[versions.length - 1]));
  }, [versions]);

  const meta =
    `v${note.version} · ${note.author_id} · ${note.size_bytes}B · ` +
    `updated ${note.updated_at}`;

  return (
    <section className="editor">
      <div className="editor-head">
        <input value={title} onChange={(e) => { setTitle(e.target.value); setDirty(true); }} />
        <span className="note-meta">{meta}</span>
      </div>

      {conflict && (
        <div className="conflict-banner">
          This note changed elsewhere (version conflict).
          <button onClick={onConflictReload}>Reload latest</button>
        </div>
      )}

      <textarea
        value={content}
        onChange={(e) => { setContent(e.target.value); setDirty(true); }}
        spellCheck={false}
        placeholder="Note content…"
      />

      <div className="editor-actions">
        <button className="primary" disabled={!dirty} onClick={() => onSave(content)}>
          Save
        </button>
        <button disabled={!dirty || !title.trim()} onClick={() => onRename(title)}>
          Rename
        </button>
        <select value={revertTarget} onChange={(e) => setRevertTarget(e.target.value)}>
          {versions.map((v) => <option key={v} value={v}>v{v}</option>)}
        </select>
        <button disabled={versions.length < 2} onClick={() => onRevert(Number(revertTarget))}>
          Revert
        </button>
        <button disabled={versions.length < 1} onClick={() => onPreview(Number(revertTarget))}>
          Preview
        </button>
        <span className="spacer" />
        <button className="danger" onClick={onDelete}>Delete</button>
      </div>
    </section>
  );
}
