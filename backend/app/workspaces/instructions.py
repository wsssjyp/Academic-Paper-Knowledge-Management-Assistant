"""Project instructions become executable only after explicit immutable publication."""
import json
from fastapi import HTTPException
from app.workspaces.shared import user_root, checked, revision, compare, atomic_write, manual_write
from app.workspaces.service import safe_path


class ProjectInstructions:
    def root(self, user_id, project_id):
        # Project ownership must also be verified by API callers.
        return checked(user_root(user_id) / "projects" / safe_path(project_id) / "instructions")

    def preview(self, user_id, project_id):
        root = self.root(user_id, project_id)
        draft = checked(root, "draft.md")
        data = draft.read_bytes() if draft.exists() else b""
        pointer = checked(root, "published.json")
        published = json.loads(pointer.read_text()) if pointer.exists() else None
        return {"content": data.decode("utf-8"), "revision": revision(data) if draft.exists() else None, "published": published,
                "notice": "项目指令不能覆盖系统权限；材料和生成文件不会自动发布为指令。"}

    async def edit(self, user_id, project_id, content, expected):
        data = content.encode("utf-8")
        if len(data) > 100_000:
            raise HTTPException(413, "Project instructions are too large")
        async with manual_write(user_id):
            target = checked(self.root(user_id, project_id), "draft.md")
            compare(target, expected)
            atomic_write(target, data)
        return self.preview(user_id, project_id)

    async def publish(self, user_id, project_id, expected, confirmed):
        if confirmed is not True:
            raise HTTPException(422, "Explicit publication confirmation is required")
        async with manual_write(user_id):
            root = self.root(user_id, project_id)
            draft = checked(root, "draft.md")
            if not draft.exists():
                raise HTTPException(404, "Save instructions before publishing")
            compare(draft, expected)
            data = draft.read_bytes()
            version = revision(data)
            target = checked(root, f"versions/{version}/AGENTS.md")
            if target.exists():
                if revision(target.read_bytes()) != version:
                    raise HTTPException(409, "Published instruction integrity failure")
            else:
                atomic_write(target, data)
            atomic_write(checked(root, "published.json"), json.dumps({"version": version, "entry": f"versions/{version}/AGENTS.md", "sha256": version}).encode())
        return self.preview(user_id, project_id)


project_instructions = ProjectInstructions()
