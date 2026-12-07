"""Compatibility entry point for the converter's MCFX extraction cache."""

from pathlib import Path
import sqlite3
import tempfile

from infrastructure.mcfx_archive import extract_mcfx
from conversion.errors import ConversionError


def unpackMcfx(mcfxPath: Path, tempdirPath):
    """Preserve extraction caching and ownership; raise on invalid archives."""
    temporary = None
    try:
        if tempdirPath is None:
            # The caller, rather than this wrapper's scope, owns successful extraction's lifetime.
            temporary = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
            destination = Path(temporary.name)
        else:
            destination = Path(tempdirPath)
        result = extract_mcfx(mcfxPath, destination, reuse_existing=True)
    except (OSError, ValueError, sqlite3.Error) as error:
        if temporary is not None:
            temporary.cleanup()
        raise ConversionError(f'Failure unpacking MCFX: {error}') from error
    return temporary, result.mcf_path
