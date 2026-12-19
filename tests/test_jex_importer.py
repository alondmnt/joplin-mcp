"""Regression tests for JEX extraction and generic import delegation."""

import io
import tarfile
import tempfile
from unittest.mock import patch

import pytest

from joplin_mcp.imports import ImportOptions
from joplin_mcp.imports.importers import GenericImporter, JEXImporter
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


async def test_generic_import_preserves_all_jex_notes(valid_jex):
    notes = await GenericImporter().parse(str(valid_jex))
    assert {note.title for note in notes} == {"First note", "Second note"}
    assert all("generic-import" in note.tags for note in notes)


async def test_generic_directory_skips_rejected_jex_without_fallback(
    valid_jex, tmp_path
):
    with tarfile.open(valid_jex, "a") as archive:
        link = tarfile.TarInfo("alias")
        link.type = tarfile.SYMTYPE
        link.linkname = "two.md"
        archive.addfile(link)

    importer = GenericImporter()
    with pytest.raises(ImportProcessingError, match="Unsafe JEX member"):
        await importer.parse(str(valid_jex))

    (tmp_path / "other.md").write_text("# Other\n\nText", encoding="utf-8")
    notes = await importer.parse(str(tmp_path))
    assert len(notes) == 1
    assert notes[0].metadata["original_format"] == "markdown"


async def test_generic_directory_delegates_nested_raw_export(tmp_path):
    export = tmp_path / "export"
    (export / "resources").mkdir(parents=True)
    (export / "one.md").write_text("RAW title\n\nBody", encoding="utf-8")
    notes = await GenericImporter().parse(str(tmp_path))
    assert len(notes) == 1
    assert notes[0].metadata["original_format"] == "raw"


async def test_generic_directory_preserves_all_delegated_notes(valid_jex, tmp_path):
    (tmp_path / "table.csv").write_text(
        "item,price\nApple,1\nPear,2\n", encoding="utf-8"
    )
    (tmp_path / "page.html").write_text("<h1>Page</h1><p>Body</p>", encoding="utf-8")
    options = ImportOptions(import_options={"csv_import_mode": "rows"})
    notes = await GenericImporter(options).parse(str(tmp_path))
    assert {note.title for note in notes} == {
        "First note",
        "Second note",
        "Apple",
        "Pear",
        "Page",
    }
    assert all("generic-import" in note.tags for note in notes)
