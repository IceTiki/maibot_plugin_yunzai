"""Regenerate the fully synthetic gacha archive from the pool definitions below."""

from datetime import datetime, timedelta
import gzip
from io import BytesIO
import json
from pathlib import Path


POOLS = {
    "200": (600, ("七七", "莫娜"), 61),
    "301": (2800, ("刻晴", "温迪", "琴"), 73),
    "302": (550, ("天空之刃", "天空之翼"), 57),
    "500": (50, ("阿贝多", "天空之卷"), 31),
}


def generate_archive() -> bytes:
    """Return the compressed JSON for a new synthetic archive."""
    start = datetime(2024, 8, 1, 8)
    logs = {}
    record_id = 1
    for pool, (size, five_stars, interval) in POOLS.items():
        rows = []
        for index in range(size):
            if index % interval == 0:
                name = five_stars[index // interval % len(five_stars)]
                item_type = "武器" if pool == "302" or name == "天空之卷" else "角色"
                rank = "5"
            elif index % 9 == 0:
                name, item_type, rank = "西风剑", "武器", "4"
            else:
                name, item_type, rank = "冷刃", "武器", "3"
            timestamp = start + timedelta(hours=index // 10)
            rows.append(
                {
                    "id": str(record_id),
                    "time": timestamp.isoformat(sep=" "),
                    "name": name,
                    "item_type": item_type,
                    "rank_type": rank,
                    "gacha_type": pool,
                }
            )
            record_id += 1
        logs[pool] = rows
    payload = json.dumps(
        {"uid": "100000001", "gachaLog": logs},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    buffer = BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as archive:
        archive.write(payload)
    return buffer.getvalue()


if __name__ == "__main__":
    Path(__file__).with_name("gacha-anonymous.json.gz").write_bytes(generate_archive())
