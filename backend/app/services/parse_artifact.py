"""Versioned, bounded references to durable parsing output."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.paper import ParsedPaper


class ParseArtifact(BaseModel):
    version: Literal[2] = 2
    paper: dict[str, Any]
    revision: str
    manifest_ref: str
    batch_refs: list[str]
    merged_ref: str
    merged_sha256: str
    markdown_bytes: int
    max_markdown_bytes: int = 16 * 1024 * 1024
    manifest_sha256: str = ""
    batch_sha256: list[str] = Field(default_factory=list)
    assets: list[dict[str, Any]] = Field(default_factory=list)
    statistics: dict[str, int] = Field(default_factory=dict)

    @property
    def paper_id(self) -> str:
        return self.paper['paper_id']

    @property
    def file_hash(self) -> str:
        return self.paper['file_hash']

    def _checked_path(self, value: str, *, upload_root=None) -> Path:
        from app.config import settings
        if self.paper_id in {'.', '..'} or not re.fullmatch(r'[A-Za-z0-9_.-]{1,160}', self.paper_id):
            raise ValueError('Invalid parsing artifact paper identity')
        trusted = Path(upload_root or settings.upload_path).resolve()
        raw = Path(value).absolute()
        expected = trusted / 'parsed' / self.paper_id
        if not raw.resolve().is_relative_to(expected):
            raise ValueError('Invalid parsing artifact reference')
        for component in (raw, *raw.parents):
            if component.is_symlink():
                raise ValueError('Symlink in parsing artifact reference')
            if component == trusted:
                break
        return raw

    def load_paper(self, *, upload_root=None) -> ParsedPaper:
        from app.services.parser import compute_file_hash
        manifest = self._checked_path(self.manifest_ref, upload_root=upload_root)
        if self.manifest_sha256:
            if manifest.stat().st_size > 4 * 1024**2 or compute_file_hash(manifest) != self.manifest_sha256:
                raise ValueError('Parsing artifact manifest hash mismatch')
        if self.batch_sha256 and len(self.batch_sha256) != len(self.batch_refs):
            raise ValueError('Parsing artifact batch inventory mismatch')
        for index, batch in enumerate(self.batch_refs):
            path = self._checked_path(batch, upload_root=upload_root)
            if self.batch_sha256 and (path.stat().st_size > self.max_markdown_bytes
                    or compute_file_hash(path) != self.batch_sha256[index]):
                raise ValueError('Parsing artifact batch hash mismatch')
        for asset in self.assets:
            path = self._checked_path(asset['ref'], upload_root=upload_root)
            if path.stat().st_size != asset['bytes'] or compute_file_hash(path) != asset['sha256']:
                raise ValueError('Parsing artifact image hash mismatch')
        path = self._checked_path(self.merged_ref, upload_root=upload_root)
        if path.stat().st_size != self.markdown_bytes or self.markdown_bytes > self.max_markdown_bytes:
            raise ValueError('Parsing artifact exceeds limit or has changed')
        with path.open('rb') as handle:
            data = handle.read(self.max_markdown_bytes + 1)
        if len(data) > self.max_markdown_bytes or hashlib.sha256(data).hexdigest() != self.merged_sha256:
            raise ValueError('Parsing artifact hash mismatch')
        return ParsedPaper.model_validate({**self.paper, 'full_text': data.decode('utf-8')})

    def cleanup_intermediates(self, *, upload_root=None) -> None:
        root = self._checked_path(self.manifest_ref, upload_root=upload_root).parent
        for path in root.iterdir():
            if path.is_file() and not path.is_symlink() and (
                path.name == 'compressed.pdf' or path.name == 'candidate.pdf'
                or path.name.startswith('batch-') and (path.suffix == '.pdf' or path.name.endswith('.raw.md'))
                or '.part' in path.name
            ):
                path.unlink(missing_ok=True)
