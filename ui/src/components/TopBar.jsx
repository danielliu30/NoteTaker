export default function TopBar({ team, setTeam, author, setAuthor, onApply }) {
  return (
    <header className="topbar">
      <div className="brand">
        <span className="mark" />
        bluestaq <small>team notes</small>
      </div>
      <div className="spacer" />
      <label className="field">Team
        <input value={team} onChange={(e) => setTeam(e.target.value)} placeholder="eng" />
      </label>
      <label className="field">Member
        <input value={author} onChange={(e) => setAuthor(e.target.value)} placeholder="alice" />
      </label>
      <button className="primary" onClick={onApply}>Apply</button>
    </header>
  );
}
