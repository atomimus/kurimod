import asyncio
import unittest
from unittest.mock import AsyncMock

from pyrogram import raw

from kurimod import Client, MessageHandler
from kurimod.types import ListenerTypes


def message_update(user_id, message_id, text):
    peer = raw.types.PeerUser(user_id=user_id)
    return raw.types.UpdateNewMessage(
        message=raw.types.Message(
            id=message_id,
            from_id=peer,
            peer_id=peer,
            date=1,
            message=text,
            entities=[],
            restriction_reason=[],
        ),
        pts=message_id,
        pts_count=1,
    )


def button_click(user_id):
    return raw.types.UpdateInlineBotCallbackQuery(
        query_id=1,
        user_id=user_id,
        msg_id=raw.types.InputBotInlineMessageID(dc_id=1, id=2, access_hash=3),
        chat_instance=1,
        data=b"confirm",
    )


class OneWorkerConversationTests(unittest.IsolatedAsyncioTestCase):
    async def test_other_chat_runs_while_conversation_waits_for_reply(self):
        client = Client(
            "conversation-test", in_memory=True, workers=1, skip_updates=True
        )
        self.addCleanup(client.executor.shutdown)
        client.invoke = AsyncMock(
            side_effect=AssertionError("Unexpected Telegram request")
        )
        dispatcher = client.dispatcher

        form_user, other_user = 101, 202
        users = {
            uid: raw.types.User(
                id=uid, first_name=str(uid), usernames=[], restriction_reason=[]
            )
            for uid in (form_user, other_user)
        }
        events = asyncio.Queue()

        def deliver(update):
            if hasattr(dispatcher, "enqueue"):
                dispatcher.enqueue(update, users=users, chats={})
            else:
                # Before 2.2.27 Kurigram put incoming packets directly on the queue.
                dispatcher.updates_queue.put_nowait((update, users, {}))

        async def expect(*event):
            observed = await asyncio.wait_for(events.get(), timeout=5)
            self.assertEqual(observed, event)

        async def on_message(client, message):
            events.put_nowait(("handled", message.chat.id, message.text))
            if message.text == "start":
                reply = await message.chat.listen(
                    user_id=message.from_user.id,
                    filters=lambda _, msg: msg.text == "reply",
                )
                events.put_nowait(("reply", reply.chat.id, reply.text))
                click = await client.listen(
                    listener_type=ListenerTypes.CALLBACK_QUERY,
                    user_id=message.from_user.id,
                    filters=lambda _, query: query.data == "confirm",
                )
                events.put_nowait(("button", click.from_user.id, click.data))

        for phase in ("initial start", "restart"):
            with self.subTest(phase=phase):
                client.add_handler(
                    MessageHandler(on_message, lambda _, msg: bool(msg.text))
                )
                await asyncio.wait_for(dispatcher.start(), timeout=5)
                try:
                    deliver(message_update(form_user, 1, "start"))
                    await expect("handled", form_user, "start")
                    self.assertTrue(client.has_listeners())

                    deliver(message_update(other_user, 2, "hello"))
                    await expect("handled", other_user, "hello")

                    deliver(message_update(form_user, 3, "reply"))
                    await expect("reply", form_user, "reply")

                    deliver(button_click(form_user))
                    await expect("button", form_user, "confirm")
                finally:
                    await asyncio.wait_for(dispatcher.stop(), timeout=5)

                self.assertTrue(events.empty())
                self.assertFalse(client.has_listeners())
                self.assertFalse(client.kurimod_handler_tasks)
        client.invoke.assert_not_called()
