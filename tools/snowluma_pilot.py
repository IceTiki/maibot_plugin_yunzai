"""Prepare or restore the tested SnowLuma inbound marker without editing input."""

from __future__ import annotations

import argparse
import difflib
import hashlib
from pathlib import Path


# SHA-256 of the fixed inbound/message_codec.py after newline normalization.
KNOWN = {"acf5657d6372775fae93d5ac77c0f283f91ddd39af49a2959a38053174f346f7"}
ANCHOR = '        if is_group_chat and group_id:\n'
MARKER = """        # Preserve the segment shape before normalization for staged cutover.
        original_segments = payload.get("message")
        additional_config["snowluma_onebot_text_only"] = (
            isinstance(original_segments, list)
            and bool(original_segments)
            and all(
                isinstance(segment, Mapping)
                and segment.get("type") == "text"
                and isinstance(segment.get("data"), Mapping)
                and isinstance(segment["data"].get("text"), str)
                for segment in original_segments
            )
        )
"""


def candidate(source: bytes, *, restore: bool = False) -> bytes:
    """Transform only an exact supported original or its exact candidate."""
    newline = b"\r\n" if b"\r\n" in source else b"\n"
    normalized = source.replace(b"\r\n", b"\n")
    text = normalized.decode("utf-8")
    if text.count(MARKER) > 1:
        raise ValueError("SnowLuma 候选标记重复")
    original = text.replace(MARKER, "", 1)
    if hashlib.sha256(original.encode("utf-8")).hexdigest() not in KNOWN:
        raise ValueError("未验证的 SnowLuma 入站编解码器版本")
    anchor = original.index(ANCHOR, original.index("        additional_config:"))
    patched = original[:anchor] + MARKER + original[anchor:]
    if text not in (original, patched):
        raise ValueError("SnowLuma 候选标记位置不一致")
    output = original if restore else patched
    return output.encode("utf-8").replace(b"\n", newline)


def write_candidate(source: Path, destination: Path, *, restore=False, diff=False) -> None:
    if source.resolve() == destination.resolve():
        raise ValueError("候选输出路径必须与输入文件不同")
    raw = source.read_bytes()
    prepared = candidate(raw, restore=restore)
    if diff:
        prepared = "".join(difflib.unified_diff(
            raw.decode("utf-8").splitlines(keepends=True),
            prepared.decode("utf-8").splitlines(keepends=True),
            "a/codecs/inbound/message_codec.py", "b/codecs/inbound/message_codec.py",
        )).encode("utf-8")
    try:
        with destination.open("xb") as output:
            output.write(prepared)
    except FileExistsError:
        if destination.read_bytes() != prepared:
            raise ValueError("候选输出已存在且内容不同") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--diff", action="store_true")
    args = parser.parse_args()
    try:
        write_candidate(args.source, args.destination, restore=args.restore, diff=args.diff)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
