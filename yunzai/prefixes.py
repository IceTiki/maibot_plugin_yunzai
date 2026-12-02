"""TRSS command prefix spelling without rewriting the original message."""

import re


_MARKER = re.compile(r"^([/＃井＊※])\s*")
_CANONICAL = {"/": "#", "＃": "#", "井": "#", "＊": "*", "※": "*"}
_STAR_RAIL = re.compile(r"^#?(?:\*|崩坏星穹铁道|星穹铁道|星铁|星轨|穹轨|星穹|崩铁|铁道)+")
_ZENLESS = re.compile(r"^#?(?:%|％|绝区零|绝区)+")


def normalize_prefix(text: str, *, slash_to_hash: bool = True) -> str:
    """Normalize the leading marker, then apply Star Rail before Zenless."""
    text = text.strip()
    marker = _MARKER.match(text)
    if marker and (marker[1] != "/" or slash_to_hash):
        text = _CANONICAL[marker[1]] + text[marker.end() :]
    if match := _STAR_RAIL.match(text):
        return "#星铁" + text[match.end() :]
    if match := _ZENLESS.match(text):
        return "#绝区零" + text[match.end() :]
    return text
