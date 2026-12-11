from fastapi import Header, HTTPException


def get_author_id(x_author_id: str | None = Header(default=None)) -> str:
    if not x_author_id:
        raise HTTPException(status_code=401, detail="missing X-Author-Id header")
    return x_author_id
