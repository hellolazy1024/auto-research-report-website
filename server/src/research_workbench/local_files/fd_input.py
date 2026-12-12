"""Read a bounded inherited regular file without resolving any filesystem path."""

import os
import stat

# The same hard ceiling accepted by the upload-limits validator.
MAX_INPUT_BYTES = 512 * 1024 * 1024


def read_inherited(descriptor, *, expected_size=None):
    before = os.fstat(descriptor)
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or not 0 <= before.st_size <= MAX_INPUT_BYTES
        or (expected_size is not None and before.st_size != expected_size)
    ):
        raise ValueError("invalid original descriptor")
    parts, offset = [], 0
    while offset < before.st_size:
        # dup()/pass_fds share the parent's open-file offset. Hashing may have
        # left it at EOF: positional reads always begin at byte zero.
        chunk = os.pread(descriptor, min(1024 * 1024, before.st_size - offset), offset)
        if not chunk:
            raise ValueError("original changed during read")
        parts.append(chunk)
        offset += len(chunk)
    after = os.fstat(descriptor)
    if (
        after.st_nlink != 1
        or any(
            getattr(before, key) != getattr(after, key)
            for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        )
        or os.pread(descriptor, 1, offset)
    ):
        raise ValueError("original changed during read")
    return b"".join(parts)
