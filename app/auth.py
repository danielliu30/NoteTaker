from fastapi import Header, HTTPException

# Role -> permissions. Ordered by capability: viewer reads, editor reads
# and writes, admin additionally deletes and manages membership.
ROLE_PERMS = {
    "viewer": {"read"},
    "editor": {"read", "write"},
    "admin": {"read", "write", "delete"},
}


def get_author_id(x_author_id: str | None = Header(default=None)) -> str:
    # MVP auth stub: identity comes from a header. Real authN would verify
    # a token here; authZ is enforced separately via memberships.
    if not x_author_id:
        raise HTTPException(status_code=401, detail="missing X-Author-Id header")
    return x_author_id


def member_role(conn, team_id: str, member_id: str) -> str | None:
    row = conn.execute(
        "SELECT role FROM memberships WHERE team_id = ? AND member_id = ?",
        (team_id, member_id),
    ).fetchone()
    return row["role"] if row else None
