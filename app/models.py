from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

# Titles are stripped and must be non-empty after stripping — "   " used
# to pass min_length=1 and produce blank notes.
TitleStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


class NoteCreate(BaseModel):
    title: TitleStr
    content: str = ""


class TitleUpdate(BaseModel):
    title: TitleStr
    expected_version: int = Field(ge=1)


class ChunkWrite(BaseModel):
    offset: int = Field(ge=0)
    data: str
    expected_version: int = Field(ge=1)
    # truncate=true replaces the ENTIRE content with `data` (offset is
    # ignored) — needed because chunk writes otherwise can't shrink a note.
    truncate: bool = False


class NoteResponse(BaseModel):
    id: str
    team_id: str
    author_id: str
    title: str
    version: int
    size_bytes: int
    created_at: str
    updated_at: str
    etag: str


class NoteDetailResponse(NoteResponse):
    content: str


class ConflictError(BaseModel):
    detail: str
    current_version: int


Role = Literal["viewer", "editor", "admin"]


class MemberUpsert(BaseModel):
    role: Role


class MemberResponse(BaseModel):
    team_id: str
    member_id: str
    role: str
    created_at: str


class RevertRequest(BaseModel):
    target_version: int = Field(ge=1)
    expected_version: int = Field(ge=1)


class VersionsResponse(BaseModel):
    versions: list[int]
    current_version: int
