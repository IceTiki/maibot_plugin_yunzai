"""Prepare the fixed genshin UID list template from local bindings and profiles."""

from .media import MiaoView
from .store import Store
from .transport import Target


def uid_list_view(store: Store, target: Target) -> MiaoView:
    """Build the account's UID list without opening credentials or fetching profiles."""
    names = {"gs": "原神", "sr": "星穹铁道", "zzz": "绝区零"}
    bindings = store.uid_list_bindings(target.owner, tuple(names))
    games = []
    for game, name in names.items():
        selected, order = bindings[game]
        rows = []
        for uid, protected in order:
            row = {"uid": uid, "type": "ck" if protected else "reg"}
            if game == "zzz":
                row.update(zzz_face=True, zzz_banner=True)
            else:
                header = store.player_header(game, uid)
                face = header.get("face") if game == "gs" else None
                avatar = min(store.avatars(game, uid), key=int, default=None)
                row.update(
                    name=header.get("name"),
                    level=header.get("level"),
                    faceId=face,
                    avatarId=avatar,
                )
            rows.append(row)
        games.append({"key": game, "name": name, "uidList": rows, "uid": selected})
    return MiaoView("uidList", {"data": {"uids": games}})
