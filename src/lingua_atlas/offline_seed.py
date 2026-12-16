"""Install verified official content into a fresh writable profile without network access."""

import hashlib
import re
import shutil
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from lingua_atlas.database import APPLICATION_IDS, SCHEMA_VERSIONS, connect
from lingua_atlas.packs import DIGEST, file_hash, read_json

MANIFEST = "offline-content.json"
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,125}")
BUFFER = 1024 * 1024


def _payload_path(root, parts):
    path = root
    for part in parts:
        path /= part
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError(f"资料路径不能是链接 · {'/'.join(parts)}")
    return path


def seed_records(seed):
    manifest = _payload_path(seed, (MANIFEST,))
    if not manifest.is_file() or manifest.stat().st_size > 2_000_000:
        raise ValueError("离线资料清单缺失或过大")
    data = read_json(manifest.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("format") != 1
            or data.get("content_schema") != SCHEMA_VERSIONS["content"]
            or not isinstance(data.get("files"), list)):
        raise ValueError("离线资料清单版本不兼容")
    records = {}
    for record in data["files"]:
        if not isinstance(record, dict) or set(record) != {"name", "bytes", "sha256"}:
            raise ValueError("离线资料清单条目无效")
        name, size, sha = record["name"], record["bytes"], record["sha256"]
        parts = name.split("/") if isinstance(name, str) else []
        if (not parts or any(not PART.fullmatch(part) or part.endswith(".") or PureWindowsPath(part).is_reserved()
                             for part in parts)
                or not (parts == ["content.sqlite3"] or (len(parts) > 1 and parts[0] in {"audio", "fonts"}))
                or name.casefold() in records or type(size) is not int or not 0 < size <= 64 * 1024**3
                or not isinstance(sha, str) or not DIGEST.fullmatch(sha)):
            raise ValueError("离线资料清单中的路径、大小或校验值无效")
        records[name.casefold()] = (tuple(parts), size, sha)
    if "content.sqlite3" not in records:
        raise ValueError("离线资料缺少官方内容库")
    return tuple(records.values())


def _copy_verified(source, target, expected_bytes, expected_hash, advance):
    if not source.is_file() or source.stat().st_size != expected_bytes:
        raise ValueError(f"离线资料缺少文件或大小不符 · {source.name}")
    digest = hashlib.sha256()
    written = 0
    with source.open("rb") as stream, target.open("xb") as output:
        while block := stream.read(BUFFER):
            written += len(block)
            if written > expected_bytes:
                raise ValueError(f"离线资料超过清单大小 · {source.name}")
            output.write(block)
            digest.update(block)
            advance(len(block))
    if written != expected_bytes or digest.hexdigest() != expected_hash:
        raise ValueError(f"离线资料校验失败 · {source.name}")


def install_seed(seed, profile, progress=None):
    """Publish content last. Existing content and all user data stay in place."""
    seed, profile = Path(seed), Path(profile)
    content = profile / "content.sqlite3"
    if content.exists():
        return False
    profile.mkdir(parents=True, exist_ok=True)
    lock = _payload_path(profile, ("offline-install-lock.sqlite3",))
    with connect(lock) as guard, guard:
        guard.execute("PRAGMA busy_timeout=180000")
        guard.execute("BEGIN IMMEDIATE")
        if content.exists():
            return False
        records = seed_records(seed)
        pending = []
        for parts, size, sha in records:
            target = _payload_path(profile, parts)
            if target.exists():
                if not target.is_file() or target.stat().st_size != size or file_hash(target) != sha:
                    raise ValueError(f"资料目录已有不同的文件 · {'/'.join(parts)}")
            else:
                pending.append((parts, size, sha))
        total = sum(size for _, size, _ in pending)
        if shutil.disk_usage(profile).free < total + 8 * BUFFER:
            raise OSError(f"本地空间不足，需要至少 {(total + 8 * BUFFER) / (1024 ** 3):.2f} GiB")
        copied = 0

        def advance(size):
            nonlocal copied
            copied += size
            if progress:
                progress(copied, total)

        with TemporaryDirectory(prefix=".official-import-", dir=profile) as holding:
            stage = Path(holding)
            for parts, size, sha in pending:
                destination = stage.joinpath(*parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                _copy_verified(_payload_path(seed, parts), destination, size, sha, advance)
            with connect(stage / "content.sqlite3", readonly=True) as db:
                if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_IDS["content"]
                        or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSIONS["content"]):
                    raise ValueError("离线内容库标识或版本不兼容")
            for parts, _, _ in sorted(pending, key=lambda row: row[0] == ("content.sqlite3",)):
                target = _payload_path(profile, parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                stage.joinpath(*parts).replace(target)
    return True
