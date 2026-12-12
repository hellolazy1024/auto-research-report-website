"""Bridge the Workbench Unix socket to the legacy chat server over SSH."""

import argparse
import asyncio
import os
import socket
import sys
from contextlib import suppress
from threading import Thread


def serve_stdio():
    # This entry point runs as an OpenSSH forced command on the maintenance host.
    # The SSH client cannot supply a destination or execute a shell command here.
    with socket.create_connection(("127.0.0.1", 8765), timeout=5) as upstream:
        upstream.settimeout(65)

        def send_request():
            try:
                while chunk := os.read(sys.stdin.fileno(), 16_384):
                    upstream.sendall(chunk)
                upstream.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        Thread(target=send_request, daemon=True).start()
        while chunk := upstream.recv(16_384):
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()


async def copy_stream(source, target):
    while chunk := await source.read(16_384):
        target.write(chunk)
        await target.drain()


async def serve_socket(args):
    command = [
        "/usr/bin/ssh",
        "-T",
        "-F",
        "/dev/null",
        "-i",
        args.identity,
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={args.known_hosts}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=2",
        "--",
        args.host,
        "chat",
    ]
    active = 0

    async def handle(reader, writer):
        nonlocal active
        if active >= 16:
            writer.close()
            return
        active += 1
        process = upload = None
        try:
            process = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
            )

            async def forward_request():
                try:
                    await copy_stream(reader, process.stdin)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    process.stdin.close()

            upload = asyncio.create_task(forward_request())
            await copy_stream(process.stdout, writer)
        except OSError:
            pass
        finally:
            if upload is not None:
                upload.cancel()
                await asyncio.gather(upload, return_exceptions=True)
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                await process.wait()
            writer.close()
            active -= 1

    os.umask(0o117)
    server = await asyncio.start_unix_server(handle, args.socket)
    os.chmod(args.socket, 0o660)
    async with server:
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("stdio")
    relay = modes.add_parser("listen")
    for key in ("socket", "identity", "known-hosts", "host"):
        relay.add_argument("--" + key, required=True)
    args = parser.parse_args()
    if args.mode == "stdio":
        with suppress(BrokenPipeError, ConnectionResetError):
            serve_stdio()
    else:
        asyncio.run(serve_socket(args))


if __name__ == "__main__":
    main()
