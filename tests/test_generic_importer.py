"""Exercise mixed directory imports through the MCP tool with an in-memory client."""

import io
import tarfile
from pathlib import Path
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
    api.get_all_notebooks.return_value = []
    api.add_notebook.side_effect = lambda title: title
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


def write_jex(path, files):
    with tarfile.open(path, "w") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))


def write_export(path):
    write_jex(
        path,
        {
            f"{title}.md": f"{title}\n\nBody".encode()
            for title in ("First note", "Second note")
        },
    )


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
    notebook_id = "a" * 32
    (export / "book.md").write_text(f"Work\n\nid: {notebook_id}\ntype_: 2")
    (export / "nested").mkdir()
    (export / "nested" / "one.md").write_text(
        f"RAW title\n\nBody\n\nparent_id: {notebook_id}\ntype_: 1"
    )
    notes = await GenericImporter().parse(str(tmp_path))
    assert len(notes) == 1
    assert notes[0].notebook == "Work"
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
    (tmp_path / "broken.md").write_text("Failed item\n\nBody\n\ntype_: 1")
    (tmp_path / "page.html").write_text("<h1>Page</h1><p>OK</p>")
    result = await import_tree(tmp_path)
    assert "STATUS: PARTIAL_SUCCESS" in result
    assert "broken.md: could not read item" in result
    assert [n.title for n in client.notes.values()] == ["Page"]


async def test_mixed_markdown_preserves_folder_notebooks(tmp_path, client):
    for name in ("A", "B"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "README.md").write_text(f"# Overview\n\nBody {name}")
    (tmp_path / "index.txt").write_text("Index")
    result = await import_tree(tmp_path)
    assert "SKIPPED_ITEMS: 0\n" in result
    assert {n.parent_id for n in client.notes.values() if n.title == "Overview"} == {
        "A",
        "B",
    }


@pytest.mark.parametrize("preserve", [True, False])
async def test_mixed_markdown_respects_frontmatter_and_options(
    tmp_path, client, preserve
):
    sub = tmp_path / "Folder"
    sub.mkdir()
    (sub / "one.md").write_text("---\nnotebook: Custom\n---\n# One\n\nBody")
    (sub / "two.markdown").write_text("# Two\n\nBody")
    (tmp_path / "index.txt").write_text("Index")
    await import_tree(tmp_path, preserve_structure=preserve)
    by_title = {n.title: n.parent_id for n in client.notes.values()}
    assert by_title["One"] == "Custom"
    assert by_title["Two"] == ("Folder" if preserve else None)


@pytest.mark.parametrize("ignored", ["resources", ".git", ".svn", "__pycache__"])
async def test_specialized_directory_scan_ignores_non_content(
    tmp_path, client, ignored
):
    (tmp_path / "data.csv").write_text("name,count\nBook,2\n")
    folder = tmp_path / ignored
    folder.mkdir()
    (folder / "extra.csv").write_text("name,count\nAttachment,3\n")
    (folder / "link.html").write_text("<h1>Link</h1>")
    result = await import_tree(tmp_path, csv_import_mode="rows")
    assert "STATUS: SUCCESS" in result
    assert [n.title for n in client.notes.values()] == ["Book"]


async def test_rename_preserves_csv_rows_before_search_index_updates(tmp_path, client):
    (tmp_path / "rows.csv").write_text("item,price\nApple,1\nApple,2\nApple,3\n")
    (tmp_path / "index.txt").write_text("Index")
    result = await import_tree(
        tmp_path, csv_import_mode="rows", handle_duplicates="rename"
    )
    assert "SKIPPED_ITEMS: 0\n" in result
    rows = {
        n.title: n.body for n in client.notes.values() if n.title.startswith("Apple")
    }
    assert set(rows) == {"Apple", "Apple (1)", "Apple (2)"}
    assert len(set(rows.values())) == 3


@pytest.mark.parametrize("mode", ["direct", "mixed", "duplicate"])
async def test_embedded_jex_resource_survives_until_link_rewrite(
    tmp_path, client, mode
):
    rid, nid, uploaded = "e" * 32, "b" * 32, "d" * 32
    files = {
        f"{nid}.md": f"Photo\n\n![art](:/{rid})\n\nid: {nid}\ntype_: 1".encode(),
        f"resources/{rid}.png": b"image data",
    }
    archive = tmp_path / "backup.jex"
    write_jex(archive, files)
    if mode == "duplicate":
        (tmp_path / "resources").mkdir()
        for name, data in files.items():
            (tmp_path / name).write_bytes(data)
    elif mode == "mixed":
        (tmp_path / "other.txt").write_text("Other")

    uploaded_files = {}

    def upload(filename):
        uploaded_files[Path(filename)] = Path(filename).read_bytes()
        return uploaded

    client.get_resource.return_value = None
    client.add_resource.side_effect = upload
    result = await import_tree(
        archive if mode == "direct" else tmp_path, attachment_handling="embed"
    )
    assert "STATUS: SUCCESS" in result
    assert list(uploaded_files.values()) == [b"image data"]
    assert [n.title for n in client.notes.values()].count("Photo") == 1
    assert any(
        f"![art](:/{uploaded})" in call.kwargs.get("body", "")
        for call in client.modify_note.call_args_list
    )
    if mode == "duplicate":
        assert (
            next(iter(uploaded_files)) == (tmp_path / f"resources/{rid}.png").resolve()
        )
    else:
        assert not next(iter(uploaded_files)).exists()


@pytest.mark.parametrize("mixed", [True, False])
async def test_jex_member_failures_reach_tool(tmp_path, client, mixed):
    archive = tmp_path / "backup.jex"
    files = {"broken.md": b"---\nis_todo: maybe\n---\nBroken\n\nText"}
    if mixed:
        files["good.md"] = b"Good\n\nBody"
        (tmp_path / "other.txt").write_text("Other")
    write_jex(archive, files)
    result = await import_tree(tmp_path if mixed else archive)
    assert ("STATUS: PARTIAL_SUCCESS" if mixed else "STATUS: FAILED") in result
    assert "FAILED_IMPORTS: 1\n" in result
    assert "backup.jex" in result and "broken.md" in result
    assert sorted(n.title for n in client.notes.values()) == (
        ["Good", "Other"] if mixed else []
    )


async def test_raw_directory_skips_markdown_attachments(tmp_path, client):
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources" / "attachment.md").write_text("Attachment\n\nBody")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "note.md").write_text("One\n\nBody\n\ntype_: 1")
    result = await import_tree(tmp_path)
    assert "STATUS: SUCCESS" in result
    assert [n.title for n in client.notes.values()] == ["One"]


async def test_rename_skips_existing_suffixes(tmp_path, client):
    (tmp_path / "fruit.csv").write_text("name,price\nApple,1\nApple,2\n")
    client.search_all.return_value = [
        SimpleNamespace(id="existing", title=title, parent_id=None)
        for title in ("Apple", "Apple (1)")
    ]
    await import_tree(tmp_path, csv_import_mode="rows", handle_duplicates="rename")
    assert [n.title for n in client.notes.values()] == ["Apple (2)", "Apple (3)"]


async def test_jex_cleanup_after_engine_failure(tmp_path, client, monkeypatch):
    archive = tmp_path / "export.jex"
    write_export(archive)
    extracted = []

    async def fail_batch(self, notes, options):
        extracted.extend(Path(n.metadata["source_file"]) for n in notes)
        if all(p.exists() for p in extracted):
            raise RuntimeError("simulated batch failure")

    monkeypatch.setattr(tools.JoplinImportEngine, "import_batch", fail_batch)
    assert "simulated batch failure" in await import_tree(archive)
    assert extracted and not any(p.exists() for p in extracted)


async def test_markdown_folders_with_resources_are_not_raw_notes(tmp_path, client):
    for folder in ("A", "B"):
        (tmp_path / folder / "resources").mkdir(parents=True)
        (tmp_path / folder / "README.md").write_text(
            f"# Overview\n\nBody {folder}\n\nNotes: good"
        )
    result = await import_tree(tmp_path)
    assert "SKIPPED_ITEMS: 0\n" in result
    assert {n.parent_id for n in client.notes.values()} == {"A", "B"}
    assert all("Notes: good" in n.body for n in client.notes.values())


async def test_overlapping_export_resource_ids_use_each_notes_own_file(
    tmp_path, client
):
    rid = "e" * 32
    filename = f"resources/{rid}.png"

    def note(title, nid):
        return f"{title}\n\n![art](:/{rid})\n\nid: {nid}\ntype_: 1".encode()

    photo = note("Photo", "a" * 32)
    (tmp_path / "resources").mkdir()
    (tmp_path / filename).write_bytes(b"current")
    (tmp_path / "photo.md").write_bytes(photo)
    write_jex(
        tmp_path / "backup.jex",
        {
            "photo.md": photo,
            "other.md": note("Other", "b" * 32),
            filename: b"backup",
        },
    )
    ids = {b"current": "c" * 32, b"backup": "d" * 32}
    client.get_resource.return_value = None
    client.add_resource.side_effect = lambda filename: ids[Path(filename).read_bytes()]
    result = await import_tree(tmp_path, attachment_handling="embed")
    assert "SUCCESSFUL_IMPORTS: 2\n" in result
    assert "SKIPPED_ITEMS: 1\n" in result
    rewritten = {
        client.notes[call.args[0]].title: call.kwargs["body"].strip()
        for call in client.modify_note.call_args_list
        if "body" in call.kwargs
    }
    assert rewritten == {
        "Photo": f"![art](:/{ids[b'current']})",
        "Other": f"![art](:/{ids[b'backup']})",
    }


@pytest.mark.parametrize("remote", [b"today", b"older", None])
async def test_attachment_reuse_requires_identical_content(tmp_path, client, remote):
    rid = "e" * 32
    archive = tmp_path / "photo.jex"
    write_jex(
        archive,
        {
            "photo.md": f"Photo\n\n![art](:/{rid})\n\ntype_: 1".encode(),
            f"resources/{rid}.png": b"today",
        },
    )
    client.get_resource.return_value = SimpleNamespace(size=5)
    if remote is None:
        client.get_resource_file.side_effect = OSError("cannot read remote file")
    else:
        client.get_resource_file.return_value = remote
    client.add_resource.return_value = "d" * 32
    result = await import_tree(archive, attachment_handling="embed")
    assert "STATUS: SUCCESS" in result
    if remote == b"today":
        client.add_resource.assert_not_called()
        assert "reused_resources=1" in result
    else:
        client.add_resource.assert_called_once()
        assert "uploaded_resources=1" in result
