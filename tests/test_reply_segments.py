"""Check the reply shapes sent by the adapter and serialized by the Host."""

import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from yunzai.character_card import CharacterCards
from yunzai.chat_tools import API, ChatTools
from yunzai.gallery import Gallery
from yunzai.store import Store
from yunzai.transport import Target, reply_id, segments


def reply(message_id: str) -> dict:
    # MaiBot's MessageComponentList serializes reply IDs in data and metadata at top level.
    return {
        "type": "reply",
        "data": message_id,
        "target_message_content": "fixture",
        "target_message_sender_id": "90004",
        "target_message_sender_nickname": "fixture",
        "target_message_sender_cardname": None,
    }


class ReplySegmentTests(unittest.IsolatedAsyncioTestCase):
    account = "90001"
    user = "90002"
    group = "90003"
    target = Target("qq", account, user, group, "", "group")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "state.sqlite")
        self.call = AsyncMock()
        self.plugin = SimpleNamespace(
            ctx=SimpleNamespace(api=SimpleNamespace(call=self.call))
        )

    def test_reply_reads_host_scalar_and_adapter_dict_without_guessing_author(self):
        host_message = {
            "type": "seglist",
            "data": [reply("-60002"), {"type": "text", "data": "#原图"}],
        }
        self.assertEqual(
            [reply_id(part) for part in segments(host_message)], ["-60002", ""]
        )
        self.assertEqual(
            reply_id(
                {
                    "type": "reply",
                    "data": {
                        "target_message_id": -60002,
                        "target_message_sender_id": "90004",
                    },
                }
            ),
            "-60002",
        )
        self.assertEqual(reply_id({"type": "reply", "data": {"id": 60002}}), "60002")
        self.assertEqual(
            reply_id({"type": "reply", "data": {"message_id": "+006"}}), "6"
        )
        for token in ("quoted", "6e1"):
            self.assertEqual(reply_id(reply(token)), token)
        for value in (
            "",
            "0",
            "-0",
            True,
            1.5,
            [],
            {},
            None,
            {"user_id": self.user},
        ):
            with self.subTest(value=value):
                self.assertEqual(reply_id({**reply(""), "data": value}), "")

    async def test_gallery_reads_reply_only_from_the_current_conversation(self):
        gallery = Gallery(self.store)
        image_bytes = b"fixture-image"
        image = {
            "type": "image",
            "data": base64.b64encode(image_bytes).decode(),
        }
        self.call.return_value = {"group_id": self.group, "message": [image]}
        parts = [reply("0"), reply("-60002")]
        self.assertEqual(
            await gallery.inputs(self.plugin, self.target, parts, 100), [image_bytes]
        )
        self.call.assert_awaited_once_with(API + "message.get_msg", message_id="-60002")

        self.call.return_value = {"group_id": "90005", "message": [image]}
        self.assertEqual(await gallery.inputs(self.plugin, self.target, parts, 100), [])
        private = Target("qq", self.account, self.user, "", "", "private")
        for sender, recipient, expected in (
            (self.user, self.account, [image_bytes]),
            (self.account, self.user, [image_bytes]),
            (self.user, "90005", []),
            ("90005", self.account, []),
            (self.account, "90005", []),
        ):
            self.call.return_value = {
                "sender": {"user_id": sender},
                "target_id": recipient,
                "message": [image],
            }
            with self.subTest(sender=sender, recipient=recipient):
                self.assertEqual(
                    await gallery.inputs(self.plugin, private, parts, 100), expected
                )

    def test_original_lookups_keep_account_peer_and_permissions(self):
        cards = CharacterCards(self.store)
        cards.gallery.read = Mock(return_value=b"fixture-image")
        cards.remember(self.target, ["-60002"], "original.png")
        self.assertEqual(
            cards.original(self.target, [reply("-60002")], True), b"fixture-image"
        )
        self.assertEqual(
            cards.original(self.target, [reply("-60002")], False),
            "已禁止获取角色原图...",
        )
        for peer in (
            Target("qq", "90005", self.user, self.group, "", "group"),
            Target("qq", self.account, self.user, "90005", "", "group"),
        ):
            self.assertIsNone(cards.original(peer, [reply("-60002")], True))
        cards.gallery.read.assert_called_once_with(self.account, "original.png")

    async def test_recall_accepts_host_reply_without_allowing_other_users(self):
        tools = ChatTools(self.store)
        queue = []
        self.plugin.config = SimpleNamespace(owners=[self.user])
        self.plugin.enabled_for = Mock(return_value=False)
        self.plugin.enqueue = lambda target, action: queue.append(action)
        parts = [reply("-60002"), reply("0"), reply("-60002"), reply("")]
        self.assertFalse(
            await tools.handle(self.plugin, self.target, "#撤回", parts, "60003")
        )
        denied = Target("qq", self.account, "90004", self.group, "", "group")
        self.plugin.enabled_for.return_value = True
        self.assertFalse(
            await tools.handle(self.plugin, denied, "#撤回", parts, "60003")
        )
        self.assertEqual(queue, [])
        self.call.return_value = {"retcode": 0}
        self.assertTrue(
            await tools.handle(self.plugin, self.target, "#撤回", parts, "60003")
        )
        self.assertEqual(len(queue), 1)
        await queue.pop()()
        self.assertEqual(
            [
                (call.args[0], call.kwargs["message_id"])
                for call in self.call.await_args_list
            ],
            [
                (API + "message.delete_msg", "60003"),
                (API + "message.delete_msg", "-60002"),
            ],
        )
