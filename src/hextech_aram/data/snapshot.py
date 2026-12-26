"""缓存清单和快照读写。只接受已知文件名，数据包内的路径不直接参与写盘。"""

import json
import re
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ..config import BANDS

BAND_FILES = ("heroes.json", "hero_augments.json", "hero_spells.json")
ARAMHEX_FILES = (
    "meta.json", "augments.json", "core_builds.json", "hero_augment_items.json",
    "hero_items.json", "item_metadata.json", *BAND_FILES,
    *(f"bands/{band}/{name}" for band in BANDS[1:] for name in BAND_FILES),
)
STATIC_FILES = (
    "static/version.json", "static/champion.json", "static/summoner.json",
    "static/cherry-augments.json", "static/arena.json",
)
ALL_FILES = ARAMHEX_FILES + STATIC_FILES
MANIFEST = "aramhex/latest.json"


class SnapshotError(ValueError):
    """清单、哈希或数据结构不符合约定。"""


def snapshot_dir(cache_dir: Path, manifest: dict) -> Path:
    patch = manifest["patch"]
    if not isinstance(patch, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", patch):
        raise SnapshotError("无效的版本号")
    if manifest["mode"] != "normal" or manifest["path"] != f"patches/{patch}/normal":
        raise SnapshotError("清单未指向该版本的常规模式")
    for name in ARAMHEX_FILES:
        digest = manifest["files"][name]["sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            raise SnapshotError(f"{name} 的 SHA-256 格式错误")
    return cache_dir / "aramhex" / patch / "normal"


def check_hash(name: str, raw: bytes, digest: str) -> None:
    if sha256(raw).hexdigest() != digest.lower():
        raise SnapshotError(f"{name} 的 SHA-256 校验失败")


def read_cache(cache_dir: Path) -> tuple[dict, dict[str, bytes]]:
    manifest = json.loads((cache_dir / MANIFEST).read_text(encoding="utf-8"))
    root = snapshot_dir(cache_dir, manifest)
    return manifest, {name: (root / name).read_bytes() for name in ALL_FILES}


def decode_files(files: dict[str, bytes], manifest: dict | None = None) -> dict[str, Any]:
    """原始字节先校验再解码。离线抽样经过裁剪，不沿用全量清单中的文件哈希。"""
    docs = {}
    for name in ALL_FILES:
        raw = files[name]
        if manifest is not None:
            digest = (manifest["files"][name]["sha256"] if name in ARAMHEX_FILES
                      else manifest["static_sha256"][name])
            check_hash(name, raw, digest)
        doc = json.loads(raw.decode("utf-8-sig"))
        expected = {"static/version.json": str, "static/cherry-augments.json": list}.get(name, dict)
        if not isinstance(doc, expected):
            raise SnapshotError(f"{name} 的 JSON 类型错误")
        docs[name] = doc
    if manifest is not None:
        meta = docs["meta.json"]
        for field in ("patch", "mode"):
            if meta[field] != manifest[field]:
                raise SnapshotError(f"meta.json 与清单的 {field} 不一致")
    return docs


def publish(cache_dir: Path, manifest: dict, files: dict[str, bytes]) -> Path:
    """所有文件就绪后才开始替换，清单最后提交。写入失败时按逆序回滚。"""
    root = snapshot_dir(cache_dir, manifest)

    def stage(parent: Path, raw: bytes) -> Path:
        # 同目录临时文件继承缓存目录的权限，避免在 Windows 上继承私有临时目录的 ACL。
        with NamedTemporaryFile(dir=parent, prefix=".sync-", delete=False) as temp:
            path = Path(temp.name)
            cleanup.callback(path.unlink, missing_ok=True)
            temp.write(raw)
        return path

    with ExitStack() as cleanup:
        changes: list[tuple[Path, Path, Path | None]] = []
        targets = [(root / name, files[name]) for name in ALL_FILES]
        targets.append((cache_dir / MANIFEST, json.dumps(manifest, ensure_ascii=False).encode()))
        for target, raw in targets:
            previous = target.read_bytes() if target.is_file() else None
            if previous == raw:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            incoming = stage(target.parent, raw)
            backup = stage(target.parent, previous) if previous is not None else None
            changes.append((incoming, target, backup))
        committed: list[tuple[Path, Path | None]] = []
        try:
            for incoming, target, backup in changes:
                incoming.replace(target)
                committed.append((target, backup))
        except OSError:
            for target, backup in reversed(committed):
                if backup is None:
                    target.unlink()
                else:
                    backup.replace(target)
            raise
    return root
