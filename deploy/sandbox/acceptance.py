"""Opt-in real OpenSandbox 1.1.1 acceptance, isolated from application volumes.

Run from the repository using its backend Python environment:
  python deploy/sandbox/acceptance.py --output /explicit/path/result.json

Required: PHASE23_SANDBOX_API_URL, PHASE23_SANDBOX_API_KEY,
PHASE23_SANDBOX_STORAGE_ROOT (absolute Linux path containing phase23 and
acceptance). Optional PHASE23_SANDBOX_IMAGE defaults to the locally built
paper-assistant-sandbox:23. This script never enables application execution.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import timedelta
import hashlib
from importlib.metadata import version
import io
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import struct
import subprocess
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4
import zipfile
import zlib


class AcceptanceFailure(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise AcceptanceFailure(message)


def png_pixel():
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\xff\0\0")) + chunk(b"IEND", b""))


def configuration():
    required = ("PHASE23_SANDBOX_API_URL", "PHASE23_SANDBOX_API_KEY", "PHASE23_SANDBOX_STORAGE_ROOT")
    values = {name: os.environ.get(name, "").strip() for name in required}
    require(all(values.values()), "Explicit PHASE23 sandbox URL, API key and acceptance storage root are required")
    origin = urlsplit(values[required[0]])
    require(origin.scheme in {"http", "https"} and origin.netloc and not origin.username
            and not origin.password and not origin.query and not origin.fragment and origin.path in {"", "/"},
            "Sandbox URL must be a management origin without credentials, query or path")
    root = PurePosixPath(values[required[2]])
    require(root.is_absolute() and ".." not in root.parts and "\\" not in str(root)
            and ":" not in str(root) and "," not in str(root)
            and "phase23" in str(root).lower() and "acceptance" in str(root).lower(),
            "Storage root must be a dedicated absolute Linux phase23 acceptance path")
    image = os.environ.get("PHASE23_SANDBOX_IMAGE", "paper-assistant-sandbox:23").strip()
    require(bool(image) and not image.startswith("-"), "A trusted prebuilt execution image is required")
    return origin, values[required[1]], str(root), image


def provision(root, image, identifier):
    """Trusted offline init creates only this UUID-owned test tree on Docker host."""
    code = "\n".join([
        "import os, pathlib, sys", "identifier = sys.argv[1]",
        "assert len(identifier) == 32 and all(c in '0123456789abcdef' for c in identifier)",
        "base = pathlib.Path('/acceptance') / identifier", "base.mkdir(mode=0o755, exist_ok=False)",
        "for name in ('inputs', 'formal', 'candidate'):",
        "    path = base / name", "    path.mkdir(mode=0o700 if name == 'candidate' else 0o755)",
        "for name in ('inputs', 'formal'):",
        "    path = base / name / 'guard.txt'", "    path.write_text('original', encoding='utf-8')",
        "    os.chown(path, 1000, 1000)", "    path.chmod(0o644)",
        "for name in ('inputs', 'formal', 'candidate'):", "    os.chown(base / name, 1000, 1000)",
    ])
    result = subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none",
        "--user=0:0", "--read-only", "--cap-drop=ALL", "--cap-add=CHOWN", "--cap-add=FOWNER",
        "--security-opt=no-new-privileges", "--volume", f"{root}:/acceptance:rw",
        "--entrypoint=/usr/bin/python3", image, "-c", code, identifier],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45)
    require(result.returncode == 0, "Trusted Docker init failed: " + result.stdout.decode("utf-8", errors="replace")[-1500:])


async def acceptance(report, output):
    require(version("opensandbox") == "1.1.1", "This acceptance requires opensandbox SDK 1.1.1")
    # Backend import does not initialize services or modify SANDBOX_ENABLED.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from app.agent.sandbox.backend import OpenSandboxBackend
    from opensandbox import Sandbox
    from opensandbox.config import ConnectionConfig
    from opensandbox.exceptions import SandboxApiException
    from opensandbox.manager import SandboxManager
    from opensandbox.models.sandboxes import Host, NetworkPolicy, SandboxFilter, Volume
    from opensandbox.transport import RetryPolicy

    origin, secret, root, image = configuration()
    identifier = report["acceptance_id"]
    report.update({"sdk_version": "1.1.1", "server_version_required": "1.1.1", "image": image,
                   "storage_root": root, "use_server_proxy": True})
    config = ConnectionConfig(domain=origin.netloc, protocol=origin.scheme, api_key=secret,
        use_server_proxy=True, retry_policy=RetryPolicy.disabled())
    tag = {"acceptance": "phase23", "acceptance_id": identifier,
           "user_id": f"phase23-{identifier}", "project_id": identifier}
    volumes = [Volume(name=name, host=Host(path=f"{root}/{identifier}/{name}"),
        mount_path=f"/workspace/{name}", read_only=name != "candidate")
        for name in ("inputs", "formal", "candidate")]
    manager = await SandboxManager.create(connection_config=config)
    instances = {}
    creation_uncertain = False

    def passed(name, **details):
        report["checks"].append({"name": name, "status": "passed", **details})
        print(f"PASS {name}", flush=True)

    async def create():
        nonlocal creation_uncertain
        creation_uncertain = True
        sandbox = await Sandbox.create(image, timeout=timedelta(minutes=5),
            ready_timeout=timedelta(seconds=90), resource={"cpu": "1", "memory": "2Gi"},
            network_policy=NetworkPolicy(default_action="deny", egress=[]),
            metadata=tag, volumes=volumes, connection_config=config)
        creation_uncertain = False
        instances[str(sandbox.id)] = sandbox
        metadata = (await sandbox.get_info()).metadata or {}
        require(all(metadata.get(key) == value for key, value in tag.items()), "Remote sandbox ownership metadata differs")
        return sandbox, OpenSandboxBackend(sandbox, 60)

    async def destroy(sandbox):
        sandbox_id = str(sandbox.id)
        try:
            metadata = (await manager.get_sandbox_info(sandbox_id)).metadata or {}
            require(all(metadata.get(key) == value for key, value in tag.items()), "Refusing cleanup of an unowned sandbox")
            await manager.kill_sandbox(sandbox_id)
            try:
                await manager.get_sandbox_info(sandbox_id)
            except SandboxApiException as exc:
                require(exc.status_code == 404, "Kill confirmation must be an explicit 404")
            else:
                raise AcceptanceFailure("Killed sandbox is still present")
            passed("destroy_confirmed_404", instance_id=sandbox_id)
            instances.pop(sandbox_id, None)
        except SandboxApiException as exc:
            if exc.status_code != 404:
                raise
            instances.pop(sandbox_id, None)
            passed("destroy_confirmed_404", instance_id=sandbox_id)
        finally:
            await sandbox.close()

    async def command(backend, code, timeout=10):
        result = await backend.aexecute(code, timeout=timeout)
        require(result.exit_code == 0, "Sandbox check failed: " + result.output[-2500:])
        return result

    async def download(backend, path):
        item = (await backend.adownload_files([path]))[0]
        require(not item.error and item.content is not None, "Sandbox artifact download failed")
        return item.content

    try:
        await asyncio.to_thread(provision, root, image, identifier)
        passed("dedicated_uid1000_storage_provisioned")
        sandbox, backend = await create()
        probe = await backend._call({"op": "probe"})
        require(probe.exit_code == 0 and probe.output.strip() == "paper-offline-v1", "Kernel isolation probe failed")
        passed("landlock_seccomp_uid1000_probe")
        files = {
            "main.tex": (r"\documentclass{article}" "\n" r"\usepackage{graphicx}" "\n"
                r"\begin{document}Phase 23 real compilation.\cite{smoke}" "\n"
                r"\includegraphics[width=1cm]{figure.png}" "\n"
                r"\immediate\write18{touch /workspace/candidate/shell-escaped}" "\n"
                r"\bibliographystyle{plain}\bibliography{refs}\end{document}" "\n").encode(),
            "refs.bib": b"@article{smoke, author={Acceptance, Sandbox}, title={Pinned Bibliography}, journal={Offline}, year={2026}}\n",
            "figure.png": png_pixel(), "persistent.txt": identifier.encode(),
        }
        uploads = await backend.aupload_files([(f"/workspace/candidate/{name}", data) for name, data in files.items()])
        require(len(uploads) == len(files) and not any(item.error for item in uploads), "Uploading test project failed")
        compilation = await backend.aexecute("cd /workspace/candidate && latexmk -norc -xelatex "
            "-interaction=nonstopmode -halt-on-error -file-line-error -latexoption=-no-shell-escape ./main.tex", timeout=60)
        artifact_dir = output.parent / (output.stem + "-" + identifier)
        artifact_dir.mkdir(parents=True, exist_ok=False)
        (artifact_dir / "compile.log").write_text(compilation.output, encoding="utf-8")
        require(compilation.exit_code == 0, "Real XeLaTeX/latexmk compilation failed; see saved compile.log")
        pdf = await download(backend, "/workspace/candidate/main.pdf")
        require(pdf.startswith(b"%PDF"), "Compilation artifact is not a PDF")
        bbl = await download(backend, "/workspace/candidate/main.bbl")
        require(b"pinned bibliography" in bbl.lower(), "latexmk did not process the bibliography")
        (artifact_dir / "preview.pdf").write_bytes(pdf)
        passed("real_xelatex_bib_png_compilation", pdf_bytes=len(pdf), revision="isolated-smoke",
            artifact_directory=str(artifact_dir))
        await command(backend, "test ! -e /workspace/candidate/shell-escaped")
        passed("shell_escape_disabled")
        zip_code = "import zipfile; z=zipfile.ZipFile('/workspace/candidate/source.zip','w',zipfile.ZIP_DEFLATED); " + "; ".join(
            f"z.write('/workspace/candidate/{name}', {name!r})" for name in files) + "; z.close()"
        await command(backend, "/usr/bin/python3 -c " + shlex.quote(zip_code))
        bundle = await download(backend, "/workspace/candidate/source.zip")
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            require(set(archive.namelist()) == set(files), "Source archive manifest differs")
            require(all(archive.read(name) == data for name, data in files.items()), "Source archive contents differ")
        (artifact_dir / "source.zip").write_bytes(bundle)
        passed("real_source_archive_download", sha256=hashlib.sha256(bundle).hexdigest())
        for mounted in ("formal", "inputs"):
            result = await backend.aexecute(f"printf changed > /workspace/{mounted}/guard.txt", timeout=10)
            require(result.exit_code != 0, f"Read-only {mounted} mount accepted a write")
            await command(backend, f"test \"$(cat /workspace/{mounted}/guard.txt)\" = original")
            passed(f"{mounted}_read_only")
        network_code = "\n".join(["import errno, socket", "try:", "    sock=socket.socket()",
            "except OSError as e:", "    assert e.errno in (errno.EPERM, errno.EACCES)",
            "    print('network-denied')", "else:", "    sock.close()", "    raise AssertionError('network syscall allowed')"])
        result = await command(backend, "/usr/bin/python3 -c " + shlex.quote(network_code))
        require("network-denied" in result.output, "Network denial was not confirmed")
        passed("network_syscalls_denied")
        await command(backend, "sleep 0.1 && printf sleep-ok")
        started = time.monotonic()
        try:
            timed = await asyncio.wait_for(backend.aexecute(
                "sleep 30 && printf replayed > /workspace/candidate/timeout-replayed", timeout=1), timeout=7)
            require(timed.exit_code != 0, "Timed command completed successfully")
        except (TimeoutError, RuntimeError) as exc:
            if isinstance(exc, AcceptanceFailure):
                raise
            # An unknown result is terminal; destroy immediately, never replay.
        finally:
            await destroy(sandbox)
        elapsed = time.monotonic() - started
        require(.5 <= elapsed < 15, "Timeout did not stop execution promptly")
        passed("timeout_destroy_without_replay", attempts=1, elapsed_seconds=round(elapsed, 3))

        sandbox, backend = await create()
        persisted = await download(backend, "/workspace/candidate/persistent.txt")
        require(persisted == identifier.encode(), "Persistent candidate file did not survive sandbox destruction")
        passed("persistent_mount_after_new_instance")
        task = asyncio.create_task(backend.aexecute(
            "sleep 30 && printf replayed > /workspace/candidate/cancel-replayed", timeout=60))
        await asyncio.sleep(.5)
        require(not task.done(), "Cancellation probe exited before being cancelled")
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            await destroy(sandbox)
        passed("cancellation_destroy_without_replay", attempts=1)

        sandbox, backend = await create()
        await command(backend, "test ! -e /workspace/candidate/timeout-replayed && test ! -e /workspace/candidate/cancel-replayed")
        require(await download(backend, "/workspace/candidate/persistent.txt") == identifier.encode(), "Candidate persistence changed")
        await destroy(sandbox)
        passed("no_late_command_replay_and_final_persistence")
    finally:
        errors = []
        for sandbox in list(instances.values()):
            try:
                await destroy(sandbox)
            except Exception as exc:
                errors.append(type(exc).__name__ + ": " + str(exc).replace(secret, "<redacted>"))
        # Match only this execution's complete immutable metadata. A timed-out
        # create may have succeeded remotely even when SDK returned no handle.
        try:
            page = 1
            found = []
            while True:
                result = await manager.list_sandbox_infos(SandboxFilter(metadata=tag, page=page, page_size=100))
                found.extend(result.sandbox_infos)
                if not result.pagination.has_next_page:
                    break
                page += 1
            for info in found:
                require(all((info.metadata or {}).get(key) == value for key, value in tag.items()), "Cleanup metadata filter mismatch")
                connected = await Sandbox.connect(info.id, connection_config=config)
                await destroy(connected)
            if creation_uncertain and not found:
                errors.append("Create result remains unknown: metadata listing cannot prove late creation is impossible")
        except Exception as exc:
            errors.append(type(exc).__name__ + ": " + str(exc).replace(secret, "<redacted>"))
        finally:
            await manager.close()
        report["cleanup"] = {"confirmed": not errors, "errors": errors}
        require(not errors, "Cleanup was not fully confirmed; inspect isolated phase23 metadata before retrying")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Explicit JSON report path")
    args = parser.parse_args()
    output = args.output.resolve()
    report = {"acceptance_id": uuid4().hex, "status": "running", "checks": [],
              "scope": "real isolated SDK/TeX/kernel/persistence checks; application flag and volumes unchanged"}
    code = 1
    try:
        asyncio.run(acceptance(report, output))
        report["status"], code = "passed", 0
    except BaseException as exc:
        secret = os.environ.get("PHASE23_SANDBOX_API_KEY", "")
        message = str(exc)
        if secret:
            message = message.replace(secret, "<redacted>")
        report.update(status="failed", error={"type": type(exc).__name__, "message": message})
        print(f"FAIL {type(exc).__name__}: {message}", file=sys.stderr, flush=True)
    finally:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Report: {output}", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
