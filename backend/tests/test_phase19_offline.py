"""Exercise skill upload and immutable-release boundaries without external services."""
from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from types import SimpleNamespace

import pytest

from app.agent.skills import workspace


SKILL = b"---\nname: research-notes\ndescription: Capture experiment notes\n---\n# Notes\n"


def archive(entries: list[tuple[str, bytes]], *, mode: int | None = None) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as handle:
        for name, body in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                info.create_system = 3
                info.external_attr = mode << 16
            handle.writestr(info, body)
    return output.getvalue()


def skill_archive(*extra: tuple[str, bytes], skill: bytes = SKILL) -> bytes:
    return archive([("SKILL.md", skill), *extra])


def release(tmp_path):
    manifest, files = workspace.inspect_skill_zip(skill_archive(("scripts/run.py", b"print('ok')\n")))
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return manifest


def test_valid_archive_round_trip_and_content_identity(tmp_path):
    config = {"version": "1.2.0", "entry": "scripts/run.py", "requires": ["Python", "numpy"]}
    entries = [("SKILL.md", SKILL), ("scripts/run.py", b"print('ok')\n"), ("manifest.json", json.dumps(config).encode())]
    manifest, files = workspace.inspect_skill_zip(archive(entries))
    reordered, reordered_files = workspace.inspect_skill_zip(archive(list(reversed(entries))))
    assert manifest == reordered
    assert files == reordered_files == dict(entries)
    assert manifest["name"] == "research-notes"
    assert manifest["version"] == "1.2.0"
    assert manifest["entry"] == "scripts/run.py"
    for item in manifest["files"]:
        assert item["sha256"] == hashlib.sha256(files[item["path"]]).hexdigest()
        assert item["size_bytes"] == len(files[item["path"]])
    for name, body in files.items():
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
    workspace._verify(tmp_path, manifest)


@pytest.mark.parametrize("name", ["../escape.py", "scripts/../../escape.py", "/absolute.py", "C:/absolute.py", "scripts\\escape.py", "scripts/./run.py", "scripts//run.py"])
def test_reject_unsafe_archive_paths(name):
    # Windows' ZipInfo normalizes backslashes when writing, whereas an upload
    # created elsewhere can still contain the raw, unsafe ZIP filename.
    data = skill_archive((name.replace("\\", "/"), b"pass"))
    if "\\" in name:
        data = data.replace(name.replace("\\", "/").encode(), name.encode())
    with pytest.raises(ValueError, match="Invalid skill file path"):
        workspace.inspect_skill_zip(data)


def test_reject_raw_null_filename_before_zip_reader_truncation():
    data = skill_archive(("payload.pyXtrailing", b"pass"))
    data = data.replace(b"payload.pyXtrailing", b"payload.py\x00trailing")
    # ZipInfo retains the original name but truncates filename at NUL. Testing
    # the raw archive verifies validation before that lossy normalization.
    with zipfile.ZipFile(io.BytesIO(data)) as handle:
        entry = handle.infolist()[1]
        assert entry.orig_filename == "payload.py\x00trailing"
        assert entry.filename == "payload.py"
    with pytest.raises(ValueError, match="Invalid skill file path"):
        workspace.inspect_skill_zip(data)


@pytest.mark.parametrize("pair", [("readme.md", "README.md"), ("scripts/run.py", "scripts/RUN.py")])
def test_reject_case_colliding_archive_paths(pair):
    with pytest.raises(ValueError, match="Duplicate archive path"):
        workspace.inspect_skill_zip(skill_archive((pair[0], b"one"), (pair[1], b"two")))


@pytest.mark.parametrize("mode", [stat.S_IFLNK | 0o777, stat.S_IFIFO | 0o600, stat.S_IFCHR | 0o600, stat.S_IFSOCK | 0o600])
def test_reject_archive_links_and_special_files(mode):
    data = archive([("SKILL.md", SKILL), ("payload.py", b"../outside")], mode=mode)
    with pytest.raises(ValueError, match="Links and special files"):
        workspace.inspect_skill_zip(data)


@pytest.mark.parametrize("name", ["run.exe", "install.sh", "nested/payload.dll", "no-extension"])
def test_reject_unsupported_file_types(name):
    with pytest.raises(ValueError, match="Unsupported or encrypted"):
        workspace.inspect_skill_zip(skill_archive((name, b"payload")))


def test_nested_skill_is_not_a_root_manifest():
    with pytest.raises(ValueError, match="root SKILL.md"):
        workspace.inspect_skill_zip(archive([("nested/SKILL.md", SKILL)]))


@pytest.mark.parametrize("skill, message", [
    (b"# Missing metadata", "requires name and description frontmatter"),
    (b"---\n- not-an-object\n---\n", "frontmatter must be an object"),
    (b"---\nname: [broken\n---\n", "Invalid SKILL.md YAML"),
    (b"---\nname: Uppercase\ndescription: valid\n---\n", "Invalid skill name"),
    (b"---\nname: research-notes\n---\n", "missing description"),
    (b"---\nname: research-notes\ndescription: ' '\n---\n", "missing description"),
    (b"---\nname: 42\ndescription: valid\n---\n", "Invalid skill name"),
    (b"---\nname: research-notes\ndescription: 42\n---\n", "missing description"),
])
def test_reject_invalid_skill_metadata(skill, message):
    with pytest.raises(ValueError, match=message):
        workspace.inspect_skill_zip(skill_archive(skill=skill))


@pytest.mark.parametrize("config, message", [
    ({"requires": ["not-preinstalled"]}, "Dependencies are not preinstalled"),
    ({"requires": "python"}, "requires must be a list"),
    ({"requires": [42]}, "requires must be a list"),
    ({"entry": "missing.py"}, "entry does not exist"),
    ({"version": "../unsafe"}, "Invalid skill version"),
    (["not-an-object"], "manifest.json must be an object"),
])
def test_reject_invalid_environment_manifest(config, message):
    with pytest.raises(ValueError, match=message):
        workspace.inspect_skill_zip(skill_archive(("manifest.json", json.dumps(config).encode())))


def test_upload_limit_accepts_boundary_rejects_one_byte_over(monkeypatch):
    data = skill_archive()
    monkeypatch.setattr(workspace.settings, "workspace_skill_max_zip_bytes", len(data))
    workspace.inspect_skill_zip(data)
    monkeypatch.setattr(workspace.settings, "workspace_skill_max_zip_bytes", len(data) - 1)
    with pytest.raises(ValueError, match="upload limit"):
        workspace.inspect_skill_zip(data)


def test_unpacked_limit_applies_to_compressed_content(monkeypatch):
    payload = b"a" * 100_000
    data = skill_archive(("large.txt", payload))
    assert len(data) < len(payload) // 10
    monkeypatch.setattr(workspace.settings, "workspace_skill_max_unpacked_bytes", len(SKILL) + len(payload))
    workspace.inspect_skill_zip(data)
    monkeypatch.setattr(workspace.settings, "workspace_skill_max_unpacked_bytes", len(SKILL) + len(payload) - 1)
    with pytest.raises(ValueError, match="unpacked limit"):
        workspace.inspect_skill_zip(data)


def test_file_count_limit_checks_all_archive_entries(monkeypatch):
    data = skill_archive(("scripts/", b""), ("scripts/run.py", b"pass"))
    monkeypatch.setattr(workspace.settings, "workspace_skill_max_files", 3)
    manifest, _ = workspace.inspect_skill_zip(data)
    assert len(manifest["files"]) == 2
    monkeypatch.setattr(workspace.settings, "workspace_skill_max_files", 2)
    with pytest.raises(ValueError, match="Too many skill files"):
        workspace.inspect_skill_zip(data)


def test_verify_rejects_same_size_content_tampering(tmp_path):
    manifest = release(tmp_path)
    content = (tmp_path / "scripts/run.py").read_bytes()
    (tmp_path / "scripts/run.py").write_bytes(b"x" * len(content))
    with pytest.raises(ValueError, match="hash mismatch"):
        workspace._verify(tmp_path, manifest)


@pytest.mark.parametrize("change", ["add", "remove"])
def test_verify_rejects_file_set_changes(tmp_path, change):
    manifest = release(tmp_path)
    if change == "add":
        (tmp_path / "untracked.py").write_bytes(b"pass")
    else:
        (tmp_path / "scripts/run.py").unlink()
    with pytest.raises(ValueError, match="file set changed"):
        workspace._verify(tmp_path, manifest)


@pytest.mark.parametrize("backend, store", [("memory", object()), ("postgres", None), ("unavailable", None)])
def test_skills_require_persistent_store(monkeypatch, backend, store):
    monkeypatch.setattr(workspace, "agent_resources", SimpleNamespace(backend=backend, store=store))
    with pytest.raises(RuntimeError, match="Persistent skill Store is unavailable"):
        workspace.WorkspaceSkillService._store()


def test_skills_accept_available_postgres_store(monkeypatch):
    store = object()
    monkeypatch.setattr(workspace, "agent_resources", SimpleNamespace(backend="postgres", store=store))
    assert workspace.WorkspaceSkillService._store() is store
