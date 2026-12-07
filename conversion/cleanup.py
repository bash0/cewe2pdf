"""Release temporary files owned by a conversion or rendering operation."""

from pathlib import Path


def cleanUpTemporaryFiles(fileList, unpackedFolder):
    """Keep extracted albums alive until their owner, rather than a page, closes."""
    try:
        for filename in fileList:
            Path(filename).unlink(missing_ok=True)
    finally:
        if unpackedFolder is not None:
            unpackedFolder.cleanup()
