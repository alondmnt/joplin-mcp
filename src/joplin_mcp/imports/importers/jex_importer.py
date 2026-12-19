"""JEX (Joplin Export) file importer for Joplin MCP server."""

import os
import shutil
import tarfile
import tempfile
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from typing import List

from ..types import ImportedNote
from .base import BaseImporter, ImportProcessingError, ImportValidationError
from .raw_importer import RAWImporter


def _validated_members(tar: tarfile.TarFile) -> List[tarfile.TarInfo]:
    """Check the entire JEX before allowing any files to be written."""
    members = tar.getmembers()
    if not members:
        raise ImportValidationError("JEX file appears to be empty")

    has_content = False
    for member in members:
        # TAR names are POSIX paths. Also reject Windows separators, drives
        # and alternate data streams, regardless of the current platform.
        path = PurePosixPath(member.name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in member.name
            or ":" in member.name
            or not (member.isfile() or member.isdir())
        ):
            raise ImportValidationError(f"Unsafe JEX member: {member.name!r}")
        if member.isfile() and member.name.endswith((".md", ".json")):
            has_content = True

    if not has_content:
        raise ImportValidationError(
            "JEX file does not contain expected .md or .json files"
        )
    return members


def _extract_jex(tar: tarfile.TarFile, root: Path) -> None:
    """Copy only regular file contents into a fresh, private directory."""
    for member in _validated_members(tar):
        target = root / member.name
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue

        # Avoid restoring TAR permissions, owners or links, including on
        # Python versions without tarfile extraction filters.
        target.parent.mkdir(parents=True, exist_ok=True)
        source = tar.extractfile(member)
        if source is None:
            raise ImportProcessingError(f"Cannot read JEX member: {member.name!r}")
        with source, target.open("xb") as output:
            shutil.copyfileobj(source, output)
        # RAWImporter uses the file timestamp when note metadata omits it.
        if member.mtime is not None:
            os.utime(target, (member.mtime, member.mtime))


class JEXImporter(BaseImporter):
    """Importer for JEX (Joplin Export) files.

    JEX format is a TAR archive containing:
    - Individual .md files for each note
    - JSON metadata files for notes, notebooks, tags
    - Resources (attachments) as separate files
    - Directory structure representing notebooks

    This is Joplin's native lossless export format.
    """

    def get_supported_extensions(self) -> List[str]:
        """Get supported file extensions."""
        return ["jex"]

    def supports_directory(self) -> bool:
        """JEX format only supports individual files (TAR archives)."""
        return False

    async def validate(self, source: str) -> bool:
        """Validate that the source is a valid JEX file."""
        self.validate_file_comprehensive(Path(source))
        try:
            with tarfile.open(source, "r") as tar:
                _validated_members(tar)
        except tarfile.TarError as e:
            raise ImportValidationError(
                f"Invalid JEX file (not a valid TAR archive): {str(e)}"
            ) from e

        return True

    async def parse(self, source: str) -> List[ImportedNote]:
        """Parse JEX file and return ImportedNote objects."""
        self.parse_errors.clear()
        try:
            # Standalone parses own their temporary files. The MCP tool keeps
            # successful extractions alive until the engine finishes rewriting links.
            with ExitStack() as cleanup:
                temp_dir = cleanup.enter_context(tempfile.TemporaryDirectory())
                # Check the archive we actually read, even if validate() ran earlier.
                with tarfile.open(source, "r") as tar:
                    _extract_jex(tar, Path(temp_dir))
                raw = RAWImporter(self.options)
                notes = await raw.parse(temp_dir)
                for member, reason in raw.parse_errors:
                    self.parse_errors.append((member, reason.replace(temp_dir, str(source))))
                if notes and self.resource_stack is not None:
                    self.resource_stack.enter_context(cleanup.pop_all())
                return notes

        except Exception as e:
            raise ImportProcessingError(
                f"Failed to parse JEX file {source}: {e}"
            ) from e
