"""Tests for tools/trash.py - Trash management tool functions."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from joplin_mcp.notebook_utils import notebook_resolver
from joplin_mcp.tools.trash import restore_from_trash


def _get_tool_fn(tool):
    """Get the underlying function from a tool (handles both wrapped and unwrapped)."""
    if hasattr(tool, 'fn'):
        return tool.fn
    return tool


# === Tests for restore_from_trash tool ===


class TestRestoreFromTrashTool:
    """Tests for restore_from_trash tool."""

    @pytest.mark.asyncio
    @patch("joplin_mcp.note_view.clear_note_cache")
    @patch("joplin_mcp.tools.trash.get_joplin_client")
    async def test_restores_note(self, mock_get_client, mock_clear_cache):
        """Should restore a note by setting deleted_time to 0."""
        from joplin_mcp.tools.trash import restore_from_trash

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        fn = _get_tool_fn(restore_from_trash)
        result = await fn(
            item_id="12345678901234567890123456789012",
            item_type="note",
        )

        mock_client.modify_note.assert_called_once_with(
            "12345678901234567890123456789012", deleted_time=0
        )
        mock_clear_cache.assert_called_once()
        assert "RESTORE_NOTE" in result
        assert "SUCCESS" in result
        assert "12345678901234567890123456789012" in result

    @pytest.mark.asyncio
    @patch("joplin_mcp.tools.trash.notebook_resolver")
    async def test_restores_notebook(self, mock_resolver):
        """Should restore a notebook via the resolver, which invalidates the cache."""
        from joplin_mcp.tools.trash import restore_from_trash

        fn = _get_tool_fn(restore_from_trash)
        result = await fn(
            item_id="12345678901234567890123456789012",
            item_type="notebook",
        )

        mock_resolver.modify_notebook.assert_called_once_with(
            "12345678901234567890123456789012", deleted_time=0
        )
        assert "RESTORE_NOTEBOOK" in result
        assert "SUCCESS" in result
        assert "12345678901234567890123456789012" in result

    @pytest.mark.asyncio
    @patch("joplin_mcp.tools.trash.get_joplin_client")
    async def test_rejects_invalid_item_type(self, mock_get_client):
        """Should raise ValueError for invalid item_type."""
        from joplin_mcp.tools.trash import restore_from_trash

        mock_get_client.return_value = MagicMock()

        fn = _get_tool_fn(restore_from_trash)
        with pytest.raises(ValueError, match="item_type must be"):
            await fn(
                item_id="12345678901234567890123456789012",
                item_type="tag",
            )

    @pytest.mark.asyncio
    @patch("joplin_mcp.note_view.clear_note_cache")
    @patch("joplin_mcp.tools.trash.get_joplin_client")
    async def test_output_format_has_uppercase_keys(self, mock_get_client, mock_clear_cache):
        """Output should use uppercase keys matching project conventions."""
        from joplin_mcp.tools.trash import restore_from_trash

        mock_get_client.return_value = MagicMock()

        fn = _get_tool_fn(restore_from_trash)
        result = await fn(
            item_id="12345678901234567890123456789012",
            item_type="note",
        )

        lines = result.strip().split("\n")
        keys = [line.split(":")[0].strip() for line in lines]
        assert keys == ["OPERATION", "STATUS", "ITEM_TYPE", "ITEM_ID", "MESSAGE"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("item_type", ["note", "notebook"])
    async def test_deny_all_allowlist_prevents_restore(self, override_config, item_type):
        """A configured deny-all scope must not restore either item type."""
        client = MagicMock()
        with (
            override_config(notebook_allowlist=[]),
            patch(
                "joplin_mcp.tools.trash.get_joplin_client", return_value=client
            ),
            patch("joplin_mcp.note_view.modify_note") as modify_note,
            patch.object(notebook_resolver, "modify_notebook") as modify_notebook,
        ):
            with pytest.raises(ValueError, match="Notebook not accessible"):
                await restore_from_trash.fn(
                    item_id="12345678901234567890123456789012",
                    item_type=item_type,
                )

        modify_note.assert_not_called()
        modify_notebook.assert_not_called()

    @pytest.mark.asyncio
    async def test_restoring_note_validates_its_parent_notebook(self, override_config):
        """An allowlisted note is restored only after checking its notebook."""
        client = MagicMock()
        client.get_note.return_value = SimpleNamespace(parent_id="parent-notebook-id")
        with (
            override_config(notebook_allowlist=["Allowed"]),
            patch(
                "joplin_mcp.tools.trash.get_joplin_client", return_value=client
            ),
            patch.object(notebook_resolver, "validate_access") as validate_access,
        ):
            result = await restore_from_trash.fn(
                item_id="12345678901234567890123456789012", item_type="note"
            )

        client.get_note.assert_called_once_with(
            "12345678901234567890123456789012", fields="id,parent_id"
        )
        validate_access.assert_called_once_with(
            "parent-notebook-id", allowlist_entries=["Allowed"]
        )
        client.modify_note.assert_called_once_with(
            "12345678901234567890123456789012", deleted_time=0
        )
        assert "SUCCESS" in result
