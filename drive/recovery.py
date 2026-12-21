"""Independent recovery copies for immutable Drive files and retained revisions."""

import hashlib
import logging
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings

from .models import Entry, FileVersion


logger = logging.getLogger(__name__)
CHUNK = 1024 * 1024
MAGIC = b"QCDR1"
DIGEST_BYTES = hashlib.sha256().digest_size


class InvalidCopy(Exception):
    """The recovery file does not belong to this blob or failed verification."""


def recovery_path(blob_id):
    return Path(settings.DRIVE_RECOVERY_ROOT) / blob_id.hex[:2] / (blob_id.hex + ".qcr")


def referenced(blob_id):
    return (Entry.objects.filter(blob_id=blob_id).exists()
            or FileVersion.objects.filter(blob_id=blob_id).exists())


@contextmanager
def _publish_new(path):
    """Make a complete file visible atomically, without overwriting a concurrent writer."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".pending", delete=False) as stream:
        pending = Path(stream.name)
        try:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if os.name == "nt":
                os.rename(pending, path)
            else:
                # Only link the pending file in this same directory, never the primary.
                os.link(pending, path)
        finally:
            stream.close()
            pending.unlink(missing_ok=True)


def _stream_digest(source, size, *, output=None, checkpoint=None):
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        if checkpoint:
            checkpoint()
        block = source.read(min(remaining, CHUNK))
        if not block:
            raise InvalidCopy("File is incomplete.")
        if output is not None:
            output.write(block)
        remaining -= len(block)
        digest.update(block)
    return digest.digest()


def protect(blob_id, primary, size, *, checkpoint=None):
    """Store a separate byte copy after validation, before publishing a new Drive entry."""
    destination = recovery_path(blob_id)
    with primary.open("rb") as source, _publish_new(destination) as output:
        output.write(MAGIC + blob_id.bytes)
        digest = _stream_digest(source, size, output=output, checkpoint=checkpoint)
        if source.read(1):
            raise InvalidCopy("File is larger than expected.")
        output.write(digest)
    return digest


def verify(blob_id, size, *, output=None):
    with recovery_path(blob_id).open("rb") as source:
        header = MAGIC + blob_id.bytes
        if source.read(len(header)) != header:
            raise InvalidCopy("Recovery file identity mismatch.")
        digest = _stream_digest(source, size, output=output)
        if source.read(DIGEST_BYTES + 1) != digest:
            raise InvalidCopy("Recovery file checksum mismatch.")
    return digest


def restore_missing(blob_id, primary, size):
    """Verify in a temporary file. Never recreate a file removed by a concurrent delete."""
    if not recovery_path(blob_id).is_file():
        raise FileNotFoundError(blob_id.hex)
    try:
        with _publish_new(primary) as output:
            verify(blob_id, size, output=output)
            if not referenced(blob_id):
                raise FileNotFoundError(blob_id.hex)
    except FileExistsError:
        # Another reader may have finished repairing the same file.
        if not primary.is_file() or primary.stat().st_size != size:
            raise
        return
    if not referenced(blob_id):
        primary.unlink(missing_ok=True)
        raise FileNotFoundError(blob_id.hex)
    logger.warning("Restored missing Drive blob %s from its verified recovery copy", blob_id)


def audit_blob(blob_id, primary, size, *, seed=False, repair=False):
    """Compare both copies without changing anything unless explicitly requested."""
    backup = recovery_path(blob_id)
    if not primary.exists():
        if not backup.is_file():
            raise InvalidCopy("Both copies are missing.")
        if not repair:
            verify(blob_id, size)
            raise InvalidCopy("Primary missing. A verified recovery copy is available.")
        restore_missing(blob_id, primary, size)
        return "restored"
    if not primary.is_file() or primary.stat().st_size != size:
        raise InvalidCopy("Primary size mismatch. Existing file left untouched.")
    result = "verified"
    if not backup.exists():
        if not seed:
            raise InvalidCopy("Recovery copy missing.")
        protect(blob_id, primary, size)
        if not referenced(blob_id):
            backup.unlink(missing_ok=True)
            raise InvalidCopy("File removed during backup.")
        result = "protected"
    digest = verify(blob_id, size)
    with primary.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").digest() != digest:
            raise InvalidCopy("Primary and recovery contents differ. Both left untouched.")
    return result
