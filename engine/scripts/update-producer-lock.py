"""Reproduce the producer lock from reviewed Git blobs and an identical wheel."""

import argparse
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from research_execution.producer import PRODUCER_COMMIT, verify_producer  # noqa: E402

REPOSITORY = "https://github.com/intellistream/auto-research-report"
PREFIX = "src/sage_vllm_daily/"
LOCK = Path(__file__).resolve().parents[1] / "src/research_execution/producer-lock.json"


def git(source, *args):
    return subprocess.check_output(["git", "-C", str(source), *args])


def generate(source, wheel):
    if git(source, "rev-parse", "HEAD").decode().strip() != PRODUCER_COMMIT:
        raise ValueError("source must be at the exact reviewed producer commit")
    if git(source, "status", "--porcelain", "--untracked-files=all").strip():
        raise ValueError("clean producer source required")
    project = tomllib.loads(git(source, "show", PRODUCER_COMMIT + ":pyproject.toml").decode())
    resources = project["tool"]["setuptools"]["package-data"]

    def packaged(name):
        if name.endswith(".py"):
            return True
        for package, patterns in resources.items():
            prefix = package.replace(".", "/").removeprefix("sage_vllm_daily/") + "/"
            if not name.startswith(prefix):
                continue
            parts = PurePosixPath(name.removeprefix(prefix)).parts
            if any(
                len(parts) == len(PurePosixPath(pattern).parts)
                and all(
                    fnmatchcase(part, glob)
                    for part, glob in zip(parts, PurePosixPath(pattern).parts)
                )
                for pattern in patterns
            ):
                return True
        return False

    content = {}
    with tarfile.open(fileobj=io.BytesIO(git(source, "archive", PRODUCER_COMMIT, PREFIX))) as tree:
        for member in tree:
            if member.isdir():
                continue
            name = member.name.removeprefix(PREFIX)
            path = PurePosixPath(name)
            if (
                not member.isfile()
                or not member.name.startswith(PREFIX)
                or path.is_absolute()
                or ".." in path.parts
                or path.suffix.lower() in {".pyc", ".db", ".sqlite3", ".key", ".pem", ".env"}
                or any(part in {"__pycache__", ".venv", "state"} for part in path.parts)
            ):
                raise ValueError("unsafe producer package member")
            if packaged(name):
                content[name] = tree.extractfile(member).read()
    with zipfile.ZipFile(wheel) as archive:
        names = [name for name in archive.namelist() if name.startswith("sage_vllm_daily/")]
        expected = {"sage_vllm_daily/" + name for name in content}
        if len(names) != len(set(names)) or set(names) != expected:
            raise ValueError("wheel package files differ from the reviewed Git tree")
        for name, data in content.items():
            if archive.read("sage_vllm_daily/" + name) != data:
                raise ValueError("wheel bytes differ from the reviewed Git blobs")
    return {
        "commit": PRODUCER_COMMIT,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(content.items())},
        "repository": REPOSITORY,
        "sourceTree": git(source, "rev-parse", PRODUCER_COMMIT + ":src/sage_vllm_daily")
        .decode()
        .strip(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--check", action="store_true", help="compare without writing the lock")
    parser.add_argument(
        "--installed", action="store_true", help="also verify the installed package"
    )
    args = parser.parse_args()
    try:
        lock = generate(args.source, args.wheel)
        encoded = (json.dumps(lock, indent=2, sort_keys=True) + "\n").encode()
        if args.check:
            if LOCK.read_text(encoding="utf-8") != encoded.decode():
                raise ValueError("producer lock differs from reproducible output")
        else:
            LOCK.write_bytes(encoded)
        if args.installed:
            verify_producer()
    except (ValueError, OSError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        parser.exit(1, str(error) + "\n")
    print(
        json.dumps(
            {
                "commit": lock["commit"],
                "sourceTree": lock["sourceTree"],
                "files": len(lock["files"]),
            }
        )
    )


if __name__ == "__main__":
    main()
