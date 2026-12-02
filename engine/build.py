"""Prepare the offline calculator from the pinned upstream Git tree."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

REVISION = "01c3e7aa4582d34132ac548417ac2e09412b9638"
SOURCE_DIGEST = "2add14e289996027f09e48ac4e7cf65d4d84989c8bdea0e7a36ed695767f4893"
HERE = Path(__file__).resolve().parent
MODELS = "Base Character Artifact ArtifactSet Avatar ProfileDmg Material Weapon Abyss RoleCombat HardChallenge".split()


def prepare(source: Path, dest: Path) -> None:
    """Select the numeric rules, metadata and model dependencies for the worker."""

    def copy(local: str) -> None:
        target = dest / local
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / local, target)

    for local in [
        "LICENSE",
        "tools/path.js",
        "components/Meta.js",
        "components/MiaoError.js",
        "components/Data.js",
        "components/Format.js",
        "components/common/Elem.js",
        "models/avatar/AvatarUtil.js",
        "models/avatar/MysAvatar.js",
        "models/serv/api/MysPanelApi.js",
        "models/serv/api/MysPanelData.js",
        "models/serv/api/MysPanelMappings.js",
        "models/serv/api/MysPanelHSRApi.js",
        "models/serv/api/MysPanelHSRData.js",
        "models/serv/api/MysPanelHSRMappings.js",
        "models/serv/api/EnkaData.js",
        "models/serv/api/EnkaApi.js",
        "models/serv/api/EnkaHSRApi.js",
        "models/serv/api/MiaoApi.js",
        "models/serv/api/MiaoData.js",
        "models/serv/api/MggApi.js",
        "models/serv/api/HutaoApi.js",
        "models/serv/api/HomoApi.js",
        "models/serv/api/AvocadoApi.js",
        "models/avatar/ProfileAvatar.js",
    ]:
        copy(local)
    for model in MODELS:
        copy(f"models/{model}.js")
    for folder in [
        "models/artis",
        "models/attr",
        "models/character",
        "models/dmg",
        "resources/meta-gs",
        "resources/meta-sr",
    ]:
        for path in sorted((source / folder).rglob("*")):
            if path.suffix in {".js", ".json"}:
                copy(path.relative_to(source).as_posix())
    (dest / "package.json").write_text(
        json.dumps(
            {
                "type": "module",
                "imports": {
                    "#miao": "./components/index.js",
                    "#miao.models": "./models/index.js",
                    "#miao.path": "./tools/path.js",
                },
            }
        ),
        encoding="utf-8",
    )
    (dest / "models/index.js").write_text(
        "\n".join(
            f"export {{default as {model}}} from './{model}.js'" for model in MODELS
        ),
        encoding="utf-8",
    )
    (dest / "components/index.js").write_text(
        "export {default as Data} from './Data.js'\n"
        "export {default as Format} from './Format.js'\n"
        "export {default as Meta} from './Meta.js'\n"
        "export {default as MiaoError} from './MiaoError.js'\n"
        "export const Cfg = {get: (key, fallback) => fallback}\n"
        "export const Common = {cfg: () => false}\n",
        encoding="utf-8",
    )
    path = dest / "models/character/CharImg.js"
    data = path.read_text(encoding="utf-8").replace(
        "import sizeOf from 'image-size'", ""
    )
    start, end = data.index("  getCardImg ("), data.index("  getRandomImg (")
    data = data[:start] + data[end:]
    data = data.replace(
        "const rPath = ", "const rPath = process.env.YUNZAI_MIAO_RESOURCES || "
    )
    data = data.replace(
        "getProfileImgPool (name, isSuper = false)",
        "getProfileImgPool (name, isSuper = false, sources = CharImg.getProfileImgSrc())",
    ).replace("lodash.forEach(CharImg.getProfileImgSrc(), (src)", "lodash.forEach(sources, (src)")
    path.write_text(data, encoding="utf-8")
    path = dest / "models/avatar/ProfileAvatar.js"
    data = path.read_text(encoding="utf-8")
    methods = data[data.index("  isProfile (") : data.index("  getServ (")]
    methods = methods.replace(
        "getCostumeSplash (profile, game = 'gs')",
        "getCostumeSplash (profile, game = 'gs', select = (name, tier) =>\n"
        "    lodash.sample(CharImg.getProfileImgPool(name, tier === 'super')))",
    ).replace(
        """let imgs = CharImg.getProfileImgPool(name, tier === 'super')
      if (imgs.length > 0) {
        return lodash.sample(imgs)
      }""",
        """let image = select(name, tier)
      if (image) return image""",
    )
    path.write_text(
        "import lodash from 'lodash'\nimport CharImg from '../character/CharImg.js'\n"
        "import { Cfg } from '#miao'\nexport default {\n" + methods + "}\n",
        encoding="utf-8",
    )
    path = dest / "components/Data.js"
    data = path.read_text(encoding="utf-8")
    start, end = data.index("const _path"), data.index("let Data")
    data = data[:start] + "const getRoot = () => miaoPath\n\n" + data[end:]
    data = data.replace(
        "import { rootPath }",
        "import { pathToFileURL } from 'node:url'\nimport { miaoPath }",
    )
    data = data.replace(
        "import(\x60file://\x24{root}/\x24{file}?t=\x24{new Date() * 1}\x60)",
        "import(pathToFileURL(root + '/' + file).href)",
    )
    path.write_text(data, encoding="utf-8")
    path = dest / "models/ProfileDmg.js"
    data = path.read_text(encoding="utf-8").replace(
        "import(\x60file://\x24{cfgPath.path}\x60)",
        "import(pathToFileURL(cfgPath.path).href)",
    )
    path.write_text(
        "import { pathToFileURL } from 'node:url'\n" + data, encoding="utf-8"
    )
    # Only the numeric part and argument grammar are required by the worker.
    growth = (source / "apps/profile/ProfileGrow.js").read_text(encoding="utf-8")
    constants = growth[: growth.index("const ProfileGrow =")].replace(
        "Material, Player, Weapon", "Material, Weapon"
    )
    grammar = growth[
        growth.index("  parseMsg (") : growth.index("  async renderChar (")
    ]
    functions = growth[growth.index("  checkChar (") :]
    (dest / "growth.js").write_text(
        constants + "const ProfileGrow = {\n" + grammar + functions, encoding="utf-8"
    )
    (dest / "REVISION").write_text(REVISION, encoding="ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--checkout", type=Path, help="Existing miao-plugin Git repository"
    )
    parser.add_argument("--archive", type=Path, help="Verified, data-only source ZIP")
    parser.add_argument(
        "--export-archive",
        type=Path,
        help="Write a portable source pack from the checkout",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        checkout = args.checkout or work / "miao"
        if args.checkout is None and not args.archive:
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "remote",
                    "add",
                    "origin",
                    "https://github.com/yoimiya-kokomi/miao-plugin.git",
                ],
                check=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "fetch",
                    "--filter=blob:none",
                    "--depth=1",
                    "origin",
                    REVISION,
                ],
                check=True,
            )
        data = (
            args.archive.read_bytes()
            if args.archive
            else subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "archive",
                    "--format=zip",
                    REVISION,
                    "LICENSE",
                    "tools/path.js",
                    "components",
                    "models",
                    "apps/profile/ProfileGrow.js",
                    ":(glob)resources/meta-*/**/*.js",
                    ":(glob)resources/meta-*/**/*.json",
                ]
            )
        )
        src = work / "source"
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            digest = hashlib.sha256()
            for name in sorted(n for n in archive.namelist() if not n.endswith("/")):
                digest.update(
                    name.encode()
                    + bytes([0])
                    + hashlib.sha256(archive.read(name)).digest()
                )
            if digest.hexdigest() != SOURCE_DIGEST:
                raise ValueError("规则归档的内容与固定提交不一致")
            archive.extractall(src)
        if args.export_archive:
            args.export_archive.write_bytes(data)
            return
        with tempfile.TemporaryDirectory(dir=HERE) as stage:
            ready = Path(stage) / "runtime"
            prepare(src, ready)
            dest = HERE / "runtime"
            if dest.exists():
                if (dest / "REVISION").read_text() != REVISION:
                    raise RuntimeError("Existing runtime has another revision")
                dest.rename(Path(stage) / "previous")
            try:
                ready.rename(dest)
            except OSError:
                if (Path(stage) / "previous").exists():
                    (Path(stage) / "previous").rename(dest)
                raise


if __name__ == "__main__":
    main()
