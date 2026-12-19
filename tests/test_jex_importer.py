"""Regression tests for JEX archive extraction."""

import io
import tarfile
import tempfile
from unittest.mock import patch

import pytest

from joplin_mcp.imports.importers import JEXImporter
from joplin_mcp.imports.importers.base import (
    ImportProcessingError,
    ImportValidationError,
)

pytestmark = pytest.mark.asyncio


def add_file(archive, name, content):
    member = tarfile.TarInfo(name)
    member.size = len(content)
    member.mtime = 1_700_000_000
    archive.addfile(member, io.BytesIO(content))


@pytest.fixture
def valid_jex(tmp_path):
    path = tmp_path / "export.jex"
    with tarfile.open(path, "w") as archive:
        add_file(archive, "./one.md", b"First note\n\nFirst body\n")
        add_file(archive, "two.md", b"Second note\n\nSecond body\n")
        directory = tarfile.TarInfo("resources/")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        add_file(archive, "resources/images/photo.png", b"image data")
    return path


async def test_valid_jex(valid_jex):
    importer = JEXImporter()
    assert await importer.validate(str(valid_jex))
    notes = await importer.parse(str(valid_jex))
    assert {note.title: note.body.strip() for note in notes} == {
        "First note": "First body",
        "Second note": "Second body",
    }
    assert all(note.updated_time.timestamp() == 1_700_000_000 for note in notes)


@pytest.mark.parametrize(
    "name, kind",
    [
        ("../outside.txt", tarfile.REGTYPE),
        ("resources/../file", tarfile.REGTYPE),
        ("absolute", tarfile.REGTYPE),
        (r"..\outside.txt", tarfile.REGTYPE),
        ("C:/outside.txt", tarfile.REGTYPE),
        ("link", tarfile.SYMTYPE),
        ("link", tarfile.LNKTYPE),
        ("pipe", tarfile.FIFOTYPE),
        ("device", tarfile.CHRTYPE),
        ("device", tarfile.BLKTYPE),
    ],
)
async def test_unsafe_member_rejected_before_extraction(
    valid_jex, tmp_path, monkeypatch, name, kind
):
    # Keep even the potential escape destinations inside pytest's scratch area.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    outside = tmp_path / "outside.txt"
    member = tarfile.TarInfo(str(outside) if name == "absolute" else name)
    member.type = kind
    if member.issym():
        member.linkname = ".."
    elif member.islnk():
        member.linkname = "two.md"
    with tarfile.open(valid_jex, "a") as archive:
        archive.addfile(member)
        if member.issym():
            add_file(archive, "link/outside.txt", b"unexpected")

    importer = JEXImporter()
    with pytest.raises(ImportValidationError, match="Unsafe JEX member"):
        await importer.validate(str(valid_jex))
    # parse() must be safe on its own, even if validation was skipped.
    with patch.object(tarfile.TarFile, "extractfile") as read_member:
        with pytest.raises(ImportProcessingError, match="Unsafe JEX member"):
            await importer.parse(str(valid_jex))
        read_member.assert_not_called()
    assert not outside.exists()
