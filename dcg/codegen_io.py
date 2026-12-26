"""独立发布已生成的文本产物，并支持尽力回滚。"""
from __future__ import annotations

import os
import shutil
import tempfile
from typing import Iterable


def publish_artifacts(
    artifacts: Iterable[tuple[str, str]],
    gen_dir: str,
    *,
    os_module=os,
    tempfile_module=tempfile,
    shutil_module=shutil,
) -> None:
    """暂存并发布多个文本产物，并在失败时尽力恢复已发布文件。"""
    staged = []
    backups = {}
    published = []
    try:
        for target, text in artifacts:
            fd, tmp = tempfile_module.mkstemp(
                prefix="." + os_module.path.basename(target) + ".",
                suffix=".tmp",
                dir=gen_dir,
            )
            staged.append((target, tmp))
            with os_module.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        for target, _ in staged:
            if os_module.path.exists(target):
                fd, backup = tempfile_module.mkstemp(
                    prefix="." + os_module.path.basename(target) + ".",
                    suffix=".bak",
                    dir=gen_dir,
                )
                os_module.close(fd)
                shutil_module.copyfile(target, backup)
                backups[target] = backup
        for target, tmp in staged:
            os_module.replace(tmp, target)
            published.append(target)
    except BaseException:
        for target in reversed(published):
            backup = backups.get(target)
            try:
                if backup is not None:
                    os_module.replace(backup, target)
                    backups.pop(target, None)
                elif os_module.path.exists(target):
                    os_module.unlink(target)
            except OSError:
                # 保留原始失败；恢复只能尽力而为。
                pass
        raise
    finally:
        for _, tmp in staged:
            if os_module.path.exists(tmp):
                os_module.unlink(tmp)
        for backup in backups.values():
            if os_module.path.exists(backup):
                os_module.unlink(backup)
