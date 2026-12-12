import pytest
from pydantic import ValidationError

from app.models import ChunkWrite, NoteCreate, TitleUpdate


def test_note_create_defaults():
    n = NoteCreate(title="t")
    assert n.content == ""


def test_note_create_rejects_empty_title():
    with pytest.raises(ValidationError):
        NoteCreate(title="")


def test_chunk_write_rejects_negative_offset():
    with pytest.raises(ValidationError):
        ChunkWrite(offset=-1, data="x", expected_version=1)


def test_chunk_write_rejects_zero_version():
    with pytest.raises(ValidationError):
        ChunkWrite(offset=0, data="x", expected_version=0)


def test_title_update_requires_version():
    with pytest.raises(ValidationError):
        TitleUpdate(title="t")


def test_title_is_stripped_and_blank_rejected():
    n = NoteCreate(title="  hello  ")
    assert n.title == "hello"
    with pytest.raises(ValidationError):
        NoteCreate(title="   ")
    with pytest.raises(ValidationError):
        TitleUpdate(title=" \t ", expected_version=1)


def test_chunk_write_offset_optional_only_for_truncate():
    w = ChunkWrite(data="x", expected_version=1, truncate=True)
    assert w.offset is None
    with pytest.raises(ValidationError):
        ChunkWrite(data="x", expected_version=1)  # no offset, no truncate
    w2 = ChunkWrite(offset=0, data="x", expected_version=1)
    assert w2.offset == 0
