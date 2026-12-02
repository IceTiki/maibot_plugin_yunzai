"""Install the pinned Miao artwork alongside the standalone rendering worker."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from build import HERE, REVISION

EXTENSIONS = {
    ".css",
    ".webp",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".svg",
}


GENSHIN_REVISION = "0290a17cd42c52671e3130fe4a0a5aa38a64faa4"


def install(
    stream: BinaryIO, destination: Path, templates: dict[str, str] | None = None
) -> int:
    """Extract static resources from a Git archive, replacing each file atomically."""
    destination = destination.resolve()
    count = 0
    templates = dict(templates or {})
    with tarfile.open(fileobj=stream, mode="r|*") as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            relative = PurePosixPath(*name.parts[1:]).as_posix()
            if (
                not item.isfile()
                or name.parts[:1] != ("resources",)
                or (name.suffix.lower() not in EXTENSIONS and relative not in templates)
            ):
                continue
            target = destination.joinpath(*name.parts[1:]).resolve()
            if not target.is_relative_to(destination):
                raise ValueError("资源路径超出安装目录")
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                temporary = Path(out.name)
                try:
                    with archive.extractfile(item) as source:
                        shutil.copyfileobj(source, out)
                    out.close()
                    if relative in templates:
                        if hashlib.sha256(
                            temporary.read_bytes()
                        ).hexdigest() != templates.pop(relative):
                            raise ValueError("便笺模板版本不匹配")
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
            count += 1
    if templates:
        raise ValueError("资源归档缺少原版模板")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--game-plugin", choices=("miao", "genshin"), default="miao")
    args = parser.parse_args()
    is_genshin = args.game_plugin == "genshin"
    revision = GENSHIN_REVISION if is_genshin else REVISION
    destination = args.destination or HERE / (
        "genshin-visuals" if is_genshin else "visuals"
    )
    templates = (
        json.loads((HERE / "genshin-templates.json").read_text()) if is_genshin else {}
    )
    with subprocess.Popen(
        ["git", "-C", str(args.checkout), "archive", revision, "resources"],
        stdout=subprocess.PIPE,
    ) as process:
        count = install(process.stdout, destination, templates)
        if process.wait():
            raise RuntimeError("读取固定版本资源失败")
    print(f"已安装 {count} 个 {args.game_plugin} 资源")


if __name__ == "__main__":
    main()
