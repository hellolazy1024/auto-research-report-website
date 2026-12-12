"""One parse per child; limits apply before parser and imaging imports."""

import argparse
import hashlib
import json
import os
import resource
import sys

resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024 * 1024, 1536 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_CPU, (150, 150))
resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))

from .errors import ParseError, issue  # noqa: E402
from .fd_input import read_inherited  # noqa: E402
from .parsing import parse_content  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fd", type=int, required=True)
    parser.add_argument("--bytes", type=int, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("format", choices=("pdf", "txt", "md", "html"))
    args = parser.parse_args()
    try:
        options = json.loads(sys.stdin.read(262144))
        try:
            raw = read_inherited(args.fd, expected_size=args.bytes)
            if hashlib.sha256(raw).hexdigest() != args.sha256:
                raise ValueError("original digest changed")
        except (OSError, ValueError):
            raise ParseError("original_missing", "storage") from None
        finally:
            os.close(args.fd)
        result = parse_content(raw, args.format, options)
        output = dict(ok=True, result=result)
    except ParseError as error:
        output = dict(ok=False, error=error.problem)
    except MemoryError:
        output = dict(ok=False, error=issue("parse_resource_limit", "service", retryable=True))
    except Exception:
        output = dict(ok=False, error=issue("parser_failed", "service", retryable=True))
    sys.stdout.write(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
