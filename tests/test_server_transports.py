"""Server transport dispatch tests; no network listener is started."""

from unittest.mock import MagicMock, patch

import pytest

from joplin_mcp import fastmcp_server


def _run_main(monkeypatch, transport, *, compat=None):
    if compat is None:
        monkeypatch.delenv("MCP_HTTP_COMPAT", raising=False)
    else:
        monkeypatch.setenv("MCP_HTTP_COMPAT", compat)

    with (
        patch.object(fastmcp_server, "get_config_load_error", return_value=None),
        patch.object(
            fastmcp_server, "register_tools", return_value=["ping_joplin"]
        ),
        patch.object(
            fastmcp_server, "get_joplin_client", return_value=MagicMock()
        ),
        patch.object(
            fastmcp_server.notebook_resolver, "validate_allowlist_at_startup"
        ),
        patch.object(fastmcp_server.mcp, "run") as run,
        patch.object(fastmcp_server, "run_compat_server") as compat_run,
    ):
        fastmcp_server.main(
            transport=transport,
            host="0.0.0.0",
            port=9123,
            path="/custom-mcp",
            log_level="warning",
        )
    return run, compat_run


@pytest.mark.parametrize("transport", ["http", "streamable-http", "http-streamable"])
def test_http_transport_spellings_start_streamable_http(monkeypatch, transport):
    """Every supported spelling starts HTTP with the requested bind settings."""
    run, compat_run = _run_main(monkeypatch, transport)

    run.assert_called_once_with(
        transport="http",
        host="0.0.0.0",
        port=9123,
        path="/custom-mcp",
        log_level="warning",
    )
    compat_run.assert_not_called()


def test_stdio_transport_does_not_receive_http_options(monkeypatch):
    run, compat_run = _run_main(monkeypatch, "stdio")

    run.assert_called_once_with(transport="stdio")
    compat_run.assert_not_called()


def test_sse_transport_starts_sse(monkeypatch):
    run, compat_run = _run_main(monkeypatch, "sse")

    run.assert_called_once_with(
        transport="sse",
        host="0.0.0.0",
        port=9123,
        path="/custom-mcp",
        log_level="warning",
    )
    compat_run.assert_not_called()


@pytest.mark.parametrize(
    ("transport", "compat"),
    [
        ("http-compat", None),
        ("http", "true"),
        ("streamable-http", "1"),
    ],
)
def test_http_compatibility_mode_uses_combined_server(monkeypatch, transport, compat):
    run, compat_run = _run_main(monkeypatch, transport, compat=compat)

    compat_run.assert_called_once_with(
        host="0.0.0.0",
        port=9123,
        path="/custom-mcp",
        log_level="warning",
        force_json_post=True,
    )
    run.assert_not_called()


def test_unknown_transport_is_rejected_without_starting_a_server(monkeypatch):
    """A typo must not silently expose STDIO instead of the requested network service."""
    with patch.object(fastmcp_server.mcp, "run") as outer_run:
        with pytest.raises(ValueError, match="Unknown transport"):
            _run_main(monkeypatch, "streamable_http")

    outer_run.assert_not_called()
