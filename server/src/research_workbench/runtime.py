"""One website dispatcher process per persistent directory."""

import os
import stat
from pathlib import Path


def open_private_directory(directory: Path, *, create=False):
    """Pin a POSIX directory without following links or unsafe writable ancestors."""
    directory = Path(directory).expanduser()
    if ".." in directory.parts:
        raise ValueError("parent traversal is not allowed")
    directory = directory.absolute()
    ancestor_flags = (
        getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    )
    leaf_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(
        directory.anchor, ancestor_flags if len(directory.parts) > 1 else leaf_flags
    )
    try:
        for index, component in enumerate(directory.parts[1:]):
            metadata = os.fstat(descriptor)
            if metadata.st_mode & stat.S_IWOTH and not metadata.st_mode & stat.S_ISVTX:
                raise ValueError("unsafe world-writable ancestor directory")
            flags = leaf_flags if index == len(directory.parts) - 2 else ancestor_flags
            try:
                child = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        if os.fstat(descriptor).st_mode & stat.S_IWOTH:
            raise ValueError("immediate directory must not be world-writable")
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


class InstanceLock:
    """Use an OS advisory lock, released automatically if the process exits."""

    def __init__(self, directory: Path):
        directory = Path(directory).expanduser()
        if ".." in directory.parts:
            raise ValueError("parent traversal is not allowed")
        self.directory = directory.absolute()
        self.stream = None

    def __enter__(self):
        if os.name == "posix":
            directory = open_private_directory(self.directory, create=True)
            try:
                descriptor = os.open(
                    ".instance.lock",
                    os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    metadata = os.fstat(descriptor)
                    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                        raise ValueError("instance lock must be a regular file with one link")
                    os.fchmod(descriptor, 0o600)
                    self.stream = os.fdopen(descriptor, "r+b")
                except BaseException:
                    os.close(descriptor)
                    raise
            finally:
                os.close(directory)
        else:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(self.directory / ".instance.lock", os.O_RDWR | os.O_CREAT, 0o600)
            self.stream = os.fdopen(descriptor, "r+b")
        try:
            if os.name == "nt":
                import msvcrt

                if self.stream.seek(0, os.SEEK_END) == 0:
                    self.stream.write(b"0")
                    self.stream.flush()
                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            self.stream = None
            raise RuntimeError("Research data directory is already in use") from exc
        return self

    def __exit__(self, *_):
        if self.stream is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        finally:
            self.stream.close()
            self.stream = None
