"""Exercise mixed directory imports through the MCP tool with an in-memory client."""

import io
import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from joplin_mcp.config import JoplinMCPConfig
from joplin_mcp.imports import tools
from joplin_mcp.imports.importers import GenericImporter
from joplin_mcp.imports.importers.base import ImportValidationError

pytestmark = pytest.mark.asyncio


@pytest.fixture
def client(monkeypatch):
    api = MagicMock()
    api.search_all.return_value = []
    api.add_tag.return_value = "tag-id"
    api.notes = {}

    def add_note(**kwargs):
        key = str(len(api.notes) + 1)
        api.notes[key] = SimpleNamespace(**kwargs)
        return key

    api.add_note.side_effect = add_note
    api.get_note.side_effect = lambda key, **kwargs: api.notes[key]
    monkeypatch.setattr(tools, "get_joplin_client", lambda: api)
    monkeypatch.setattr(tools.JoplinMCPConfig, "load", lambda: JoplinMCPConfig())
    return api


def write_export(path):
    with tarfile.open(path, "w") as archive:
        for title in ("First note", "Second note"):
            member = tarfile.TarInfo(title + ".md")
            content = f"{title}\n\nBody".encode()
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))


async def import_tree(path, **options):
    return await tools.import_from_file.fn(
        str(path), target_notebook=None, import_options=options
    )


@pytest.mark.parametrize(
    "filename, content, titles",
    [
        ("note.md", "# Other\n\nBody", ["Other"]),
        ("table.csv", "item,price\nApple,1\nPear,2\n", ["Apple", "Pear"]),
        ("page.html", "<h1>Page</h1><p>Text</p>", ["Page"]),
    ],
)
async def test_auto_detect_mixed_directory(tmp_path, client, filename, content, titles):
    write_export(tmp_path / "export.jex")
    (tmp_path / filename).write_text(content, encoding="utf-8")
    result = await import_tree(tmp_path, csv_import_mode="rows")
    assert "STATUS: SUCCESS" in result
    assert sorted(n.title for n in client.notes.values()) == sorted(
        ["First note", "Second note", *titles]
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_raw_export_does_not_hide_siblings(tmp_path, client, nested):
    folder = tmp_path / "export" if nested else tmp_path
    (folder / "resources").mkdir(parents=True)
    (folder / "resources" / "attachment.csv").write_text("a,b\n1,2\n")
    (folder / "one.md").write_text("RAW title\n\nBody\n\ntype_: 1")
    (folder / "book.md").write_text("Notebook\n\ntype_: 2")
    (folder / "table.csv").write_text("item,price\nApple,1\nPear,2\n")
    write_export(folder / "export.jex")
    result = await import_tree(tmp_path, csv_import_mode="rows")
    assert "STATUS: SUCCESS" in result
    assert "TOTAL_PROCESSED: 5\n" in result
    assert sorted(n.title for n in client.notes.values()) == [
        "Apple",
        "First note",
        "Pear",
        "RAW title",
        "Second note",
    ]


async def test_nested_raw_export_preserves_metadata(tmp_path):
    export = tmp_path / "export"
    (export / "resources").mkdir(parents=True)
    (export / "one.md").write_text("RAW title\n\nBody")
    notes = await GenericImporter().parse(str(tmp_path))
    assert len(notes) == 1
    assert notes[0].metadata["original_format"] == "raw"


async def test_rejected_file_is_counted_without_fallback(tmp_path, client):
    (tmp_path / "too_big.md").write_text("x" * (1024 * 1024 + 1))
    (tmp_path / "other.html").write_text("<h1>Other</h1><p>OK</p>")
    result = await import_tree(tmp_path, max_file_size_mb=1)
    assert "STATUS: PARTIAL_SUCCESS" in result
    assert "TOTAL_PROCESSED: 2\n" in result
    assert "FAILED_IMPORTS: 1\n" in result
    assert "too_big.md" in result
    assert [n.title for n in client.notes.values()] == ["Other"]


async def test_parse_failures_are_reported_even_if_every_file_fails(tmp_path, client):
    bad = tmp_path / "invalid.jex"
    bad.write_text("invalid export")
    result = await import_tree(tmp_path)
    assert "STATUS: FAILED" in result
    assert "FAILED_IMPORTS: 1\n" in result
    assert "invalid.jex" in result
    client.add_note.assert_not_called()

    (tmp_path / "other.md").write_text("# Other\n\nText")
    result = await import_tree(tmp_path)
    assert "STATUS: PARTIAL_SUCCESS" in result
    assert "FAILED_IMPORTS: 1\n" in result
    assert "invalid.jex" in result
    assert [n.title for n in client.notes.values()] == ["Other"]


async def test_generic_errors_are_local_to_one_parse(tmp_path):
    bad = tmp_path / "invalid.jex"
    bad.write_text("invalid export")
    importer = GenericImporter()
    with pytest.raises(ImportValidationError):
        await importer.parse(str(bad))
    assert await importer.parse(str(tmp_path)) == []
    assert len(importer.parse_errors) == 1
    write_export(bad)
    notes = await importer.parse(str(tmp_path))
    assert len(notes) == 2
    assert all("generic-import" in note.tags for note in notes)
    assert importer.parse_errors == []


async def test_failed_raw_item_in_mixed_directory_is_reported(
    tmp_path, client, monkeypatch
):
    from joplin_mcp.imports.importers import RAWImporter

    async def fail_read(self, path, resources, notebooks):
        raise OSError("could not read item")

    monkeypatch.setattr(RAWImporter, "_parse_md_file", fail_read)
    (tmp_path / "resources").mkdir()
    (tmp_path / "broken.md").write_text("Failed item\n\nBody")
    (tmp_path / "page.html").write_text("<h1>Page</h1><p>OK</p>")
    result = await import_tree(tmp_path)
    assert "STATUS: PARTIAL_SUCCESS" in result
    assert "broken.md: could not read item" in result
    assert [n.title for n in client.notes.values()] == ["Page"]
