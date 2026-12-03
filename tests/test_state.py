import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

os.environ.setdefault("TWITCH_CLIENT_ID", "test-client")
os.environ.setdefault("TWITCH_CLIENT_SECRET", "test-secret")
os.environ.setdefault("TWITCH_BOT_ID", "test-bot")
os.environ.setdefault("TWITCH_OWNER_ID", "test-owner")

from commands_bot.actions import ActionOutput
from commands_bot.state import PersistentState


class PersistentStateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "state.json"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_actions_persist_increment_and_append(self) -> None:
        state = PersistentState(self.state_path)
        await state.apply_actions(
            [
                {"type": "increment", "variable": "missed_shots", "amount": 1},
                {"type": "append", "variable": "notes", "value": "{user}: {args}"},
            ],
            user="moderator",
            args="remember this",
        )

        reloaded = PersistentState(self.state_path)
        self.assertEqual(
            reloaded.values,
            {"missed_shots": 1, "notes": ["moderator: remember this"]},
        )

    async def test_concurrent_increments_are_not_lost(self) -> None:
        state = PersistentState(self.state_path)
        action = [{"type": "increment", "variable": "missed_shots", "amount": 1}]

        await asyncio.gather(
            *(state.apply_actions(action, user="viewer", args="") for _ in range(25))
        )

        self.assertEqual(state.values["missed_shots"], 25)
        self.assertEqual(PersistentState(self.state_path).values["missed_shots"], 25)

    async def test_invalid_action_sequence_does_not_partially_save(self) -> None:
        state = PersistentState(self.state_path)
        actions = [
            {"type": "increment", "variable": "missed_shots", "amount": 1},
            {"type": "unknown", "variable": "missed_shots"},
        ]

        with self.assertRaises(ValueError):
            await state.apply_actions(actions, user="viewer", args="")

        self.assertEqual(state.values["missed_shots"], 0)
        self.assertFalse(self.state_path.exists())

    async def test_reply_action_captures_state_at_its_position(self) -> None:
        state = PersistentState(self.state_path)
        final_values, outputs = await state.apply_actions(
            [
                {"type": "increment", "variable": "missed_shots", "amount": 1},
                {"type": "reply", "response": "Missed {state.missed_shots}"},
                {"type": "increment", "variable": "missed_shots", "amount": 1},
            ],
            user="viewer",
            args="",
        )

        self.assertEqual(final_values["missed_shots"], 2)
        self.assertEqual(
            outputs,
            [ActionOutput("Missed {state.missed_shots}", {"missed_shots": 1, "notes": []}, "reply")],
        )

    async def test_send_action_outputs_a_regular_chat_message(self) -> None:
        state = PersistentState(self.state_path)

        _, outputs = await state.apply_actions(
            [{"type": "send", "response": "Hello {user}"}],
            user="viewer",
            args="",
        )

        self.assertEqual(
            outputs,
            [ActionOutput("Hello {user}", {"missed_shots": 0, "notes": []}, "send")],
        )

    async def test_http_post_action_sends_formatted_json(self) -> None:
        received_payload: dict[str, object] = {}

        async def receive_action(request: web.Request) -> web.Response:
            received_payload.update(await request.json())
            return web.json_response({"received": True})

        app = web.Application()
        app.router.add_post("/", receive_action)
        server = TestServer(app)
        await server.start_server()
        try:
            state = PersistentState(self.state_path)
            await state.apply_actions(
                [
                    {
                        "type": "http_post",
                        "url": str(server.make_url("/")),
                        "body": '{"key":"{args}","user":"{user}"}',
                    }
                ],
                user="viewer",
                args="left",
            )
        finally:
            await server.close()

        self.assertEqual(received_payload, {"key": "left", "user": "viewer"})


if __name__ == "__main__":
    unittest.main()
