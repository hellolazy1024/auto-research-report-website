"""Real child parsers with /proc access denied, independent of parent offsets."""

import os
import subprocess

import pymupdf
import pytest
import test_local_files as harness

from research_workbench.local_files import worker

OWNER = harness.OWNER
env, files, no_network = harness.env, harness.files, harness.no_network

# Emulate the deployment's missing /proc inside an actual OS child. The real
# decoder still runs; only /proc opens and outbound connections are denied.
BOOTSTRAP = r"""
import builtins, os, resource, runpy, sys
mode, target, *tail = sys.argv[1:]
sys.argv = [target, *tail]
def proc_path(value):
    return isinstance(value, (str, bytes)) and os.fsdecode(value).startswith('/proc/')
def audit(event, args):
    if event in {'open', 'os.listdir', 'os.scandir', 'os.readlink'} and args and proc_path(args[0]):
        raise FileNotFoundError('no proc filesystem in child')
    if event == 'socket.connect':
        raise OSError('offline child')
sys.addaudithook(audit)
real_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    module = real_import(name, *args, **kwargs)
    if name == 'pymupdf' and hasattr(module, 'open') and not getattr(module, '_proc_guarded', False):
        real_open = module.open
        def guarded_open(*args, **kwargs):
            if (args and proc_path(args[0])) or proc_path(kwargs.get('filename')):
                raise FileNotFoundError('no proc filesystem in PDF decoder')
            return real_open(*args, **kwargs)
        module.open = guarded_open
        module._proc_guarded = True
    return module
builtins.__import__ = guarded_import
if mode == 'module':
    runpy.run_module(target, run_name='__main__')
    assert resource.getrlimit(resource.RLIMIT_AS) == (1536 * 1024 * 1024,) * 2
    assert resource.getrlimit(resource.RLIMIT_CPU) == (150, 150)
    assert resource.getrlimit(resource.RLIMIT_FSIZE) == (64 * 1024 * 1024,) * 2
    assert resource.getrlimit(resource.RLIMIT_NOFILE) == (128, 128)
else:
    runpy.run_path(target, run_name='__main__')
"""


@pytest.fixture
def deny_proc_child(monkeypatch):
    real = subprocess.Popen
    calls = []

    def spawn(command, **options):
        if "-m" in command and command[command.index("-m") + 1].endswith(".parse_process"):
            at = command.index("-m") + 1
            mode, target, tail = "module", command[at], command[at + 1 :]
        elif any(str(arg).endswith("/page_process.py") for arg in command):
            at = next(i for i, arg in enumerate(command) if str(arg).endswith("/page_process.py"))
            mode, target, tail = "script", command[at], command[at + 1 :]
        else:
            return real(command, **options)
        fd = options["pass_fds"][0]
        calls.append(
            dict(
                mode=mode,
                command=command,
                size=os.fstat(fd).st_size,
                offset=os.lseek(fd, 0, os.SEEK_CUR),
            )
        )
        return real([command[0], "-I", "-B", "-c", BOOTSTRAP, mode, target, *tail], **options)

    monkeypatch.setattr(worker.subprocess, "Popen", spawn)
    return calls


def pdf_bytes():
    with pymupdf.open() as document:
        for number in range(2):
            page = document.new_page()
            page.insert_text(
                (35, 65),
                f"Beginning page {number + 1}: complete offline scientific evidence with stable coordinates.",
            )
        return document.tobytes()


@pytest.mark.parametrize("fmt", ["txt", "md", "html", "pdf"])
def test_worker_real_child_reads_from_start_without_proc(files, deny_proc_child, fmt):
    raw = (
        pdf_bytes()
        if fmt == "pdf"
        else {
            "txt": "Beginning 😀\n\nComplete native text.",
            "md": "# Beginning\n\nComplete **Markdown** evidence.",
            "html": "<html><body><h1>Beginning</h1><p>Complete HTML evidence.</p><script>HIDDEN</script></body></html>",
        }[fmt].encode()
    )
    files[2].options = {"ocrCommand": "not-installed-offline-review"}
    file = harness.ready(files, text=raw, filename="offline." + fmt)
    sent = deny_proc_child[-1]
    assert sent["mode"] == "module" and sent["offset"] == sent["size"] == len(raw)
    assert not any("/proc/" in str(arg) for arg in sent["command"])
    content = files[1].content(OWNER, file["fileId"], session_id=files[-1])
    text = "\n".join(row["text"] for row in content["segments"])
    assert text.startswith("Beginning") or text.startswith("# Beginning")
    assert "HIDDEN" not in text
    if fmt == "pdf":
        assert [row["location"]["page"] for row in content["segments"]] == [1, 2]
    assert not list((files[1].root / "private-agents" / OWNER / "local-files").glob("parse-*"))


def test_single_page_real_child_also_avoids_proc(files, deny_proc_child):
    file = harness.ready(files, text=pdf_bytes(), filename="offline.pdf")
    response = files[0].get(
        f"/api/agent/local-files/{file['fileId']}/pages/2",
        params=dict(sessionId=files[-1], parseVersion=file["parseVersion"]),
    )
    assert response.status_code == 200, response.text
    assert deny_proc_child[-1]["mode"] == "script"
    with pymupdf.open(stream=response.content, filetype="pdf") as page:
        assert len(page) == 1 and "Beginning page 2" in page[0].get_text()


@pytest.mark.parametrize("mutation", ["hash", "size", "hardlink", "symlink"])
def test_invalid_original_is_never_sent_to_a_child(files, tmp_path, monkeypatch, mutation):
    response = harness.upload(files)
    file_id = response.json()["file"]["fileId"]
    owner, job = files[2].claim()
    path = files[1].root / "private-agents" / owner / "local-files" / (file_id + ".raw")
    if mutation == "hash":
        raw = path.read_bytes()
        path.write_bytes(b"X" + raw[1:])
    elif mutation == "size":
        path.write_bytes(path.read_bytes() + b"changed")
    elif mutation == "hardlink":
        os.link(path, tmp_path / "linked")
    else:
        path.unlink()
        path.symlink_to(tmp_path / "outside")
    monkeypatch.setattr(
        worker.subprocess, "Popen", lambda *a, **k: pytest.fail("invalid input spawned a child")
    )
    try:
        result = files[2].parse(owner, job)
    except OSError:
        assert mutation == "symlink"
    else:
        assert not result["ok"] and result["error"]["code"] == "original_missing"


def test_single_page_uses_anonymous_fallback_without_memfd(files, monkeypatch, deny_proc_child):
    monkeypatch.delattr(os, "memfd_create", raising=False)
    file = harness.ready(files, text=pdf_bytes(), filename="fallback.pdf")
    response = files[0].get(
        f"/api/agent/local-files/{file['fileId']}/pages/1",
        params=dict(sessionId=files[-1], parseVersion=file["parseVersion"]),
    )
    assert response.status_code == 200, response.text
    with pymupdf.open(stream=response.content, filetype="pdf") as output:
        assert "Beginning page 1" in output[0].get_text()
