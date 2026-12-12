from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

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
    # offset is required for positional writes but meaningless (and
    # optional) for truncate=true whole-content replacement.
    offset: int | None = Field(default=None, ge=0)
    data: str
    expected_version: int = Field(ge=1)
    # truncate=true replaces the ENTIRE content with `data` (offset is
    # ignored) — needed because chunk writes otherwise can't shrink a note.
    truncate: bool = False

    @model_validator(mode="after")
    def _offset_required_unless_truncate(self):
        if self.offset is None and not self.truncate:
            raise ValueError("offset is required unless truncate=true")
        return self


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


class VersionContentResponse(BaseModel):
    id: str
    requested_version: int
    version: int  # content version actually served (<= requested)
    size_bytes: int
    content: str
