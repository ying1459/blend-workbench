# SPDX-License-Identifier: GPL-3.0-or-later
"""Local full-document checkpoints, with opaque IDs, checksums and no automatic pruning."""
import hashlib
import json
from pathlib import Path
import shutil
import uuid

from .core import WorkbenchError
from .workflow_data import identifier


def file_hash(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


class Checkpoints:
    def __init__(self, root, document, budget=2 * 1024**3):
        identifier(document)
        self.root = Path(root).resolve()
        self.folder = (self.root / document).resolve()
        if not self.folder.is_relative_to(self.root):
            raise WorkbenchError("检查点目录越界。")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.document, self.budget = document, budget

    def path(self, ident, suffix):
        identifier(ident)
        path = self.folder / (ident + suffix)
        if path.is_symlink() or not path.resolve().is_relative_to(self.folder):
            raise WorkbenchError("检查点路径越界。")
        return path

    def create(self, save, owner):
        total = sum(p.stat().st_size for p in self.folder.glob("*.blend") if p.is_file())
        if total >= self.budget or shutil.disk_usage(self.folder).free < 128 * 1024**2:
            raise WorkbenchError("检查点空间不足或达到项目预算；请在设置中检查目录、整理文件后重试。")
        ident = uuid.uuid4().hex
        path = self.path(ident, ".blend")
        save(path)
        if not path.is_file() or path.stat().st_size < 12:
            raise WorkbenchError("检查点保存失败，建模代码尚未执行。")
        if total + path.stat().st_size > self.budget:
            # This is the unique file just created by us, not a user-selected path.
            path.unlink()
            raise WorkbenchError("本次检查点超过项目预算，建模代码尚未执行。")
        digest = file_hash(path)
        info = {"document": self.document, "id": ident, "sha256": digest, "owner": owner}
        self.path(ident, ".json").write_text(json.dumps(info), encoding="utf-8")
        return {"id": ident, "sha256": digest}

    def resolve(self, ref, owner):
        ident = identifier(ref["id"])
        digest = identifier(ref["sha256"], 64)
        path, manifest = self.path(ident, ".blend"), self.path(ident, ".json")
        if not path.is_file() or not manifest.is_file() or manifest.stat().st_size > 16000:
            raise WorkbenchError("本机检查点缺失；换机后需一并迁移检查点目录。")
        info = json.loads(manifest.read_text(encoding="utf-8"))
        if info != {"document": self.document, "id": ident, "sha256": digest, "owner": owner} or file_hash(path) != digest:
            raise WorkbenchError("检查点身份或文件校验不匹配，未进行恢复。")
        return path

    def working_copy(self, ref, owner):
        source = self.resolve(ref, owner)
        total = sum(p.stat().st_size for p in self.folder.glob("*.blend") if p.is_file())
        if total + source.stat().st_size > self.budget:
            raise WorkbenchError("恢复副本将超过项目检查点预算，请在设置中提高上限或先整理已备份的检查点。")
        if shutil.disk_usage(self.folder).free < source.stat().st_size + 128 * 1024**2:
            raise WorkbenchError("恢复副本空间不足。")
        target = self.path(uuid.uuid4().hex, ".blend")
        shutil.copyfile(source, target)
        return target

