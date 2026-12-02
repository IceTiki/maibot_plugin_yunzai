"""Build a source archive from the reviewed distribution file list."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "tools/distribution-files.txt"


def build(destination: Path) -> tuple[int, str]:
    """Write a deterministic archive of listed regular files and return its digest."""
    names = LIST.read_text("utf8").splitlines()
    if len(names) != len(set(names)):
        raise ValueError("分发清单中存在重复路径")
    source = io.BytesIO()
    with gzip.GzipFile(fileobj=source, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for name in names:
                relative = PurePosixPath(name)
                path = ROOT.joinpath(*relative.parts)
                if (
                    relative.is_absolute()
                    or ".." in relative.parts
                    or not path.is_file()
                    or path.resolve() != path
                ):
                    raise ValueError("清单包含无效文件路径")
                data = path.read_bytes()
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
    data = source.getvalue()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as output:
        output.write(data)
    return len(names), hashlib.sha256(data).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    count, digest = build(parser.parse_args().output)
    print(f"{count} files, SHA-256 {digest}")
