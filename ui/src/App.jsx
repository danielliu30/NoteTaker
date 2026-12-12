import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api.js";
import TopBar from "./components/TopBar.jsx";
import Sidebar from "./components/Sidebar.jsx";
import Editor from "./components/Editor.jsx";
import SidePanel from "./components/SidePanel.jsx";

export default function App() {
  const [team, setTeam] = useState(api.store.team);
  const [author, setAuthor] = useState(api.store.author);
  const [notes, setNotes] = useState([]);
  const [total, setTotal] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [preview, setPreview] = useState(null); // {requested_version, version, content}
  const PAGE = 50;
  const [query, setQuery] = useState("");
  const [note, setNote] = useState(null); // full note incl. content
  const [versions, setVersions] = useState([]);
  const [members, setMembers] = useState([]);
  const [conflict, setConflict] = useState(false);
  const [toast, setToast] = useState(null); // {msg, err}
  const toastTimer = useRef(null);

  const notify = useCallback((msg, err = false) => {
    setToast({ msg, err });
    clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 4000);
  }, []);

  const refreshNotes = useCallback(async () => {
    if (!api.store.author) { setNotes([]); setTotal(0); return; }
    try {
      const { items, total: t } = await api.listNotes(query, { limit: PAGE, offset: 0 });
      setNotes(items);
      setTotal(t);
    } catch (e) {
      notify(e.message, true);
    }
  }, [query, notify]); // eslint-disable-line

  const loadMore = useCallback(async () => {
    setLoadingMore(true);
    try {
      const { items } = await api.listNotes(query, { limit: PAGE, offset: notes.length });
      setNotes((prev) => [...prev, ...items]);
    } catch (e) {
      notify(e.message, true);
    } finally {
      setLoadingMore(false);
    }
  }, [query, notes.length, notify]);

  const refreshMembers = useCallback(async () => {
    if (!api.store.author) { setMembers([]); return; }
    try {
      setMembers(await api.listMembers());
    } catch {
      setMembers([]); // non-admins can't list members — panel just stays empty
    }
  }, []);

  const openNote = useCallback(async (id) => {
    try {
      const full = await api.getNote(id);
      setNote(full);
      setConflict(false);
      const v = await api.versions(id).catch(() => null);
      setVersions(v?.versions ?? []);
    } catch (e) {
      notify(e.message, true);
    }
  }, [notify]);

  const applyIdentity = useCallback(() => {
    if (!author.trim()) { notify("Member is required — that's your login", true); return; }
    api.store.team = team.trim() || "eng";
    api.store.author = author.trim();
    setNote(null);
    refreshNotes();
    refreshMembers();
  }, [team, author, refreshNotes, refreshMembers]);

  useEffect(() => { refreshNotes(); refreshMembers(); }, []); // eslint-disable-line
  useEffect(() => {
    const t = setTimeout(refreshNotes, 250); // debounced search
    return () => clearTimeout(t);
  }, [query]); // eslint-disable-line

  const handleError = useCallback((e) => {
    if (e instanceof ApiError && e.status === 409) setConflict(true);
    else notify(e.message, true);
  }, [notify]);

  const actions = {
    newNote: async () => {
      const title = window.prompt("Note title:", "untitled");
      if (!title) return;
      try {
        const n = await api.createNote(title);
        await refreshNotes();
        await openNote(n.id);
        notify(`Created "${n.title}"`);
      } catch (e) { handleError(e); }
    },
    upload: async (file) => {
      try {
        const n = await api.uploadNote(file);
        await refreshNotes();
        await openNote(n.id);
        notify(`Uploaded "${n.title}"`);
      } catch (e) { handleError(e); }
    },
    save: async (content) => {
      try {
        await api.saveContent(note.id, content, note.version);
        await openNote(note.id);
        await refreshNotes();
        notify("Saved");
      } catch (e) { handleError(e); }
    },
    rename: async (title) => {
      try {
        await api.renameNote(note.id, title, note.version);
        await openNote(note.id);
        await refreshNotes();
        notify(`Renamed to "${title}"`);
      } catch (e) { handleError(e); }
    },
    previewVersion: async (v) => {
      try {
        setPreview(await api.versionContent(note.id, v));
      } catch (e) { handleError(e); }
    },
    confirmPreviewRevert: async () => {
      const target = preview.requested_version;
      setPreview(null);
      try {
        await api.revert(note.id, target, note.version);
        await openNote(note.id);
        await refreshNotes();
        notify(`Reverted to v${target}`);
      } catch (e) { handleError(e); }
    },
    revert: async (target) => {
      try {
        await api.revert(note.id, target, note.version);
        await openNote(note.id);
        await refreshNotes();
        notify(`Reverted to v${target}`);
      } catch (e) { handleError(e); }
    },
    remove: async () => {
      if (!window.confirm(`Delete "${note.title}"?`)) return;
      try {
        await api.deleteNote(note.id, note.version);
        setNote(null);
        await refreshNotes();
        notify("Deleted");
      } catch (e) {
        // Always a toast — the conflict banner's "reload" makes no sense
        // for a delete (the note may already be gone).
        notify(e.message, true);
      }
    },
    reload: () => { openNote(note.id); refreshNotes(); },
  };

  const memberActions = {
    add: async (member, role) => {
      try {
        await api.upsertMember(member, role);
        await refreshMembers();
        notify(`Added ${member} as ${role}`);
      } catch (e) { handleError(e); }
    },
    remove: async (member) => {
      try {
        await api.removeMember(member);
        await refreshMembers();
        notify(`Removed ${member}`);
      } catch (e) { handleError(e); }
    },
  };

  return (
    <div className="app">
      <TopBar
        team={team} setTeam={setTeam}
        author={author} setAuthor={setAuthor}
        onApply={applyIdentity}
      />
      <div className="workspace">
        <Sidebar
          notes={notes} total={total} query={query} setQuery={setQuery}
          currentId={note?.id}
          onOpen={openNote}
          onNew={actions.newNote}
          onUpload={actions.upload}
          onLoadMore={loadMore}
          loadingMore={loadingMore}
        />
        <main className="main">
          {note ? (
            <Editor
              key={note.id}
              note={note}
              versions={versions}
              conflict={conflict}
              onConflictReload={actions.reload}
              onSave={actions.save}
              onRename={actions.rename}
              onRevert={actions.revert}
              onPreview={actions.previewVersion}
              onDelete={actions.remove}
            />
          ) : (
            <div className="empty-state">
              <div className="big">✦</div>
              <div>
                {!author
                  ? "Set Team + Member above and hit Apply — Member is your login."
                  : "Select a note, or create a new one."}
              </div>
            </div>
          )}
        </main>
        <SidePanel members={members} me={author} onMemberAdd={memberActions.add} onMemberRemove={memberActions.remove} />
      </div>
      {preview && (
        <div className="modal-overlay" onClick={() => setPreview(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <span>
                v{preview.requested_version}
                {preview.version !== preview.requested_version &&
                  ` (content from v${preview.version})`}
                {" · "}{preview.size_bytes}B
              </span>
              <button className="ghost" onClick={() => setPreview(null)}>✕</button>
            </div>
            <pre className="modal-body">{preview.content || "(empty)"}</pre>
            <div className="modal-actions">
              <button className="ghost" onClick={() => setPreview(null)}>Close</button>
              <button className="primary" onClick={actions.confirmPreviewRevert}>
                Revert to this version
              </button>
            </div>
          </div>
        </div>
      )}
      {toast && (
        <div className={`toast ${toast.err ? "err" : ""}`}>
          {toast.msg}
          <button className="ghost" onClick={() => setToast(null)}>✕</button>
        </div>
      )}
    </div>
  );
}
