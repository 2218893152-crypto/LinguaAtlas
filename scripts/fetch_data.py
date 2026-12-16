"""Download explicitly pinned HTTPS artifacts into a resumable developer cache."""

import argparse
import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.request import Request, urlopen

from lingua_atlas.packs import DIGEST, file_hash

CHUNK = 1_048_576
MAX_ARTIFACT = 400_000_000


def fetch(artifact, cache):
    name, url, digest, size = (artifact[key] for key in ("file", "url", "sha256", "bytes"))
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}", name)
            or not url.startswith("https://") or not DIGEST.fullmatch(digest)
            or type(size) is not int or not 0 < size <= MAX_ARTIFACT):
        raise ValueError("Unpinned or invalid download")
    cache.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(cache / f"{name}.lock.sqlite3", timeout=120)) as lock, lock:
        lock.execute("BEGIN IMMEDIATE")
        path = cache / name
        if path.is_symlink():
            raise ValueError(f"Unsafe cache target: {name}")
        if path.is_file() and path.stat().st_size == size and file_hash(path) == digest:
            return path, "cached"
        part = path.with_name(path.name + ".part")
        if part.is_symlink():
            raise ValueError(f"Unsafe partial download: {name}")
        offset = part.stat().st_size if part.exists() else 0
        if offset >= size:
            if offset == size and file_hash(part) == digest:
                part.replace(path)
                return path, "cached"
            part.unlink()
            offset = 0
        if shutil.disk_usage(cache).free < size:
            raise ValueError(f"Insufficient cache space for {name}")
        headers = {"User-Agent": "LinguaAtlas/0.2 (offline data preparation)", "Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        with urlopen(Request(url, headers=headers), timeout=30) as response:
            if not response.url.startswith("https://"):
                raise ValueError("Download redirected away from HTTPS")
            if response.status == 206:
                expected = f"bytes {offset}-{size-1}/{size}"
                if not offset or response.headers.get("Content-Range") != expected:
                    raise ValueError(f"Unexpected byte range for {name}")
            elif response.status == 200:
                offset = 0
            else:
                raise ValueError(f"Unexpected status {response.status} for {name}")
            with part.open("ab" if offset else "wb") as output:
                written = offset
                while block := response.read(CHUNK):
                    written += len(block)
                    if written > size:
                        raise ValueError(f"Download exceeds pinned size: {name}")
                    output.write(block)
        if part.stat().st_size != size:
            raise ValueError(f"Incomplete download: retained partial file {name}")
        if file_hash(part) != digest:
            part.unlink()
            raise ValueError(f"Download SHA-256 mismatch: {name}")
        part.replace(path)
        return path, "resumed" if offset else "downloaded"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pins", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args()
    artifacts = json.loads(args.pins.read_text(encoding="utf-8"))["artifacts"]
    names = set(args.only or artifacts)
    if not names <= artifacts.keys():
        parser.error("Unknown artifact name")
    for name in sorted(names):
        path, status = fetch(artifacts[name], args.cache)
        print(status, path, path.stat().st_size)


if __name__ == "__main__":
    main()
