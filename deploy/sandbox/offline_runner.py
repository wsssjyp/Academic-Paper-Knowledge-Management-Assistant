"""Root-owned immutable runner; inherited seccomp filter forbids all sockets."""
import base64
import ctypes
import errno
import json
import os
from pathlib import Path
import resource
import re
import sys
import platform
import stat
import signal
import time

import seccomp


def restrict_writes(scope=None):
    """Landlock ABI 3 enforces inherited writes ONLY to the task candidate tree."""
    if platform.machine() not in {"x86_64", "aarch64"}:
        raise RuntimeError("unsupported Landlock syscall architecture")
    libc = ctypes.CDLL(None, use_errno=True)
    create_ruleset, add_rule, restrict_self = 444, 445, 446
    abi = libc.syscall(create_ruleset, 0, 0, 1)
    if abi < 3:
        raise RuntimeError("Landlock ABI >= 3 required for write/rename/truncate isolation")

    class Ruleset(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    # WRITE_FILE, REMOVE_DIR/FILE, MAKE_* (DIR,REG,SOCK,FIFO,BLOCK,SYM,CHAR),
    # REFER (cross-directory links/renames), TRUNCATE. Reading/executing preinstalled
    # tools stays permitted. No global /tmp or /dev/shm write exception exists.
    writes = (1 << 1) | sum(1 << bit for bit in range(4, 15))
    reads = (1 << 0) | (1 << 2) | (1 << 3)
    attr = Ruleset(writes | reads if scope else writes)
    fd = libc.syscall(create_ruleset, ctypes.byref(attr), ctypes.sizeof(attr), 0)
    if fd < 0:
        raise RuntimeError("Landlock ruleset unavailable")
    candidates = []
    null_device = os.open("/dev/null", os.O_PATH | os.O_NOFOLLOW)
    try:
        entries = [("/workspace/candidate", writes)] if not scope else [
            *((root, reads) for root in ("/usr", "/bin", "/lib", "/lib64", "/etc",
                                        "/var/lib/texmf", "/var/cache/fontconfig", "/dev/null", *scope["read"])),
            *((root, writes | reads) for root in scope["write"]),
        ]
        for root, access in entries:
            if not Path(root).exists():
                continue
            candidate = os.open(str(Path(root).resolve()), os.O_PATH | os.O_NOFOLLOW)
            candidates.append(candidate)
            if not stat.S_ISDIR(os.fstat(candidate).st_mode):
                access &= (1 << 0) | (1 << 1) | (1 << 2) | (1 << 14)
            rule = PathRule(access, candidate)
            if libc.syscall(add_rule, fd, 1, ctypes.byref(rule), 0) < 0:
                raise RuntimeError("Landlock scope rule rejected")
        device_info = os.fstat(null_device)
        if not stat.S_ISCHR(device_info.st_mode) or os.major(device_info.st_rdev) != 1 or os.minor(device_info.st_rdev) != 3:
            raise RuntimeError("/dev/null is not the expected output discard device")
        null_rule = PathRule(1 << 1, null_device)
        if libc.syscall(add_rule, fd, 1, ctypes.byref(null_rule), 0) < 0:
            raise RuntimeError("Landlock output discard rule rejected")
        if libc.syscall(restrict_self, fd, 0) < 0:
            raise RuntimeError("Landlock restriction failed")
    finally:
        for candidate in candidates:
            os.close(candidate)
        os.close(null_device)
        os.close(fd)


def confine(scope=None):
    if os.getuid() != 1000 or os.getgid() != 1000 or any(group != 1000 for group in os.getgroups()):
        raise RuntimeError("non-root execution required")
    if ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) != 0:
        raise RuntimeError("no_new_privs unavailable")
    resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (200 * 1024 * 1024, 200 * 1024 * 1024))
    restrict_writes(scope)
    rules = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    # Block network creation/use (including loopback and inherited descriptors),
    # namespace escapes, ptrace and kernel privilege interfaces.
    for name in ("socket", "socketpair", "connect", "bind", "listen", "accept", "accept4",
                 "sendto", "sendmsg", "sendmmsg", "recvfrom", "recvmsg", "recvmmsg",
                 "ptrace", "mount", "umount2", "unshare", "setns", "bpf", "keyctl",
                 "chmod", "fchmod", "fchmodat", "chown", "fchown", "lchown", "fchownat",
                 "setxattr", "lsetxattr", "fsetxattr", "removexattr", "lremovexattr", "fremovexattr",
                 "utime", "utimes", "futimesat", "utimensat",
                 "io_uring_setup", "io_uring_enter", "io_uring_register"):
        rules.add_rule(seccomp.ERRNO(errno.EPERM), name)
    # fchmodat2 is syscall 452 on supported architectures; older libseccomp
    # databases may not know its name although a newer host kernel implements it.
    rules.add_rule(seccomp.ERRNO(errno.EPERM), 452)
    rules.load()
    os.environ.clear()
    cwd = scope["cwd"] if scope else "/workspace/candidate"
    os.chdir(cwd)
    os.environ.update(PATH="/usr/local/bin:/usr/bin:/bin", HOME=cwd,
                      TMPDIR=cwd, MPLBACKEND="Agg",
                      PYTHONDONTWRITEBYTECODE="1", LANG="C.UTF-8")
    for key in ("INPUTS", "FORMAL", "CANDIDATE", "SKILLS"):
        value = aliases.get("/workspace/" + key.lower())
        if value:
            os.environ[key] = value


def safe_path(value, write=False):
    path = Path(value)
    if not path.is_absolute():
        path = Path(scope["cwd"] if scope else "/workspace/candidate") / path
    for alias, target in sorted(aliases.items(), key=lambda item: -len(item[0])):
        if str(path) == alias or str(path).startswith(alias + "/"):
            path = Path(target) / path.relative_to(alias)
            break
    resolved = path.resolve()
    roots = [Path(p).resolve() for p in scope["write" if write else "read"]] if scope else ([Path("/workspace/candidate")] if write else [Path("/workspace")])
    if not any(resolved.is_relative_to(root) for root in roots):
        raise PermissionError("path outside permitted workspace")
    return resolved


payload = json.loads(base64.b64decode(sys.argv[1], validate=True))
scope = payload.get("scope")
aliases = payload.get("aliases", {})
if scope is not None:
    for kind in ("read", "write"):
        for value in scope[kind]:
            path = Path(value)
            if not path.is_absolute() or not path.resolve().is_relative_to("/workspace") or path.resolve() == Path("/workspace"):
                raise PermissionError("Invalid task scope")
    if not any(Path(scope["cwd"]).resolve().is_relative_to(Path(p).resolve()) for p in scope["write"]):
        raise PermissionError("Task cwd must be writable")
    scope["read"] = list(set(scope["read"] + scope["write"]))
if payload["op"] == "cleanup":
    # Management-only operation. The SDK invokes it after the task group settles.
    # Other same-uid processes must disappear before a container can be reused.
    if os.getuid() != 1000:
        raise PermissionError("Unexpected cleanup uid")
    ancestors, current = {os.getpid()}, os.getppid()
    while current > 1 and current not in ancestors:
        ancestors.add(current)
        current = int(Path(f"/proc/{current}/stat").read_text().rsplit(")", 1)[1].split()[1])
    def remaining():
        result = []
        for entry in Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and int(entry.name) not in ancestors and entry.stat().st_uid == 1000:
                    fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
                    if fields[0] != "Z":
                        result.append(int(entry.name))
            except (FileNotFoundError, ProcessLookupError):
                pass
        return result
    for _ in range(20):
        pending = remaining()
        if not pending:
            print(json.dumps({"clean": True}))
            sys.exit(0)
        for pid in pending:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(.05)
    raise RuntimeError("Task process cleanup unconfirmed")
confine(scope)
op = payload["op"]
if op == "probe":
    # Filter load success is required before reporting the immutable profile.
    print("paper-offline-v1")
elif op == "execute":
    os.execv("/bin/sh", ["sh", "-c", payload["command"]])
elif op == "upload":
    path = safe_path(payload["path"], write=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    transfer = payload["transfer"]
    if not re.fullmatch("[a-f0-9]{32}", transfer):
        raise ValueError("invalid transfer ID")
    temporary = safe_path(str(path.parent / (".upload-" + transfer)), write=True)
    flags = os.O_WRONLY | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if payload["first"] else os.O_APPEND)
    fd = os.open(temporary, flags, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(base64.b64decode(payload["content"], validate=True))
    if payload["last"]:
        os.replace(temporary, path)
elif op == "stat":
    path = safe_path(payload["path"])
    if not path.is_file():
        raise ValueError("not a regular file")
    print(path.stat().st_size)
elif op == "download":
    path = safe_path(payload["path"])
    with path.open("rb") as stream:
        stream.seek(int(payload["offset"]))
        print(base64.b64encode(stream.read(32768)).decode())
else:
    raise ValueError("unsupported operation")
