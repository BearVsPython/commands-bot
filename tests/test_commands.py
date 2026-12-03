import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("TWITCH_CLIENT_ID", "test-client")
os.environ.setdefault("TWITCH_CLIENT_SECRET", "test-secret")
os.environ.setdefault("TWITCH_BOT_ID", "test-bot")
os.environ.setdefault("TWITCH_OWNER_ID", "test-owner")

from commands_bot.actions import ActionExecutionError, ActionOutput
from commands_bot.bot import Bot


class CommandConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bot = SimpleNamespace(
            _reserved_command_names=set(),
            _validate_template=Bot._validate_template,
        )

    def validate(
        self,
        config: dict[str, object],
        state_values: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return Bot._validate_command_configs(
            self.bot,
            [config],
            state_values if state_values is not None else {},
        )[0]

    def test_disabled_setting_is_preserved(self) -> None:
        config = self.validate(
            {"name": "sample", "permission": "everyone", "actions": [], "enabled": False}
        )

        self.assertFalse(config["enabled"])

    def test_current_config_requires_enabled_field(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing fields: enabled"):
            self.validate({"name": "sample", "permission": "everyone", "actions": []})


    def test_reply_action_does_not_require_state_variable(self) -> None:
        config = self.validate(
            {
                "name": "sample",
                "permission": "everyone",
                "actions": [{"type": "reply", "response": "Hello {user}"}],
                "enabled": True,
            }
        )

        self.assertEqual(config["actions"], [{"type": "reply", "response": "Hello {user}"}])

    def test_reply_action_can_reference_a_list_state_variable(self) -> None:
        action = {"type": "reply", "response": "Notes: {state.notes}"}
        config = self.validate(
            {
                "name": "sample",
                "permission": "everyone",
                "actions": [action],
                "enabled": True,
            },
            {"notes": ["first", "second"]},
        )

        self.assertEqual(config["actions"], [action])

    def test_reply_action_still_rejects_object_state_variables(self) -> None:
        with self.assertRaisesRegex(ValueError, "scalar or list state variables"):
            self.validate(
                {
                    "name": "sample",
                    "permission": "everyone",
                    "actions": [{"type": "reply", "response": "{state.profile}"}],
                    "enabled": True,
                },
                {"profile": {"name": "viewer"}},
            )

    def test_response_joins_list_state_values_with_commas(self) -> None:
        response = Bot._render_response(
            "Notes: {state.notes}",
            {"notes": ["first", "second"]},
            user="viewer",
            args="",
        )

        self.assertEqual(response, "Notes: first, second")

    def test_send_action_uses_shared_chat_message_schema(self) -> None:
        config = self.validate(
            {
                "name": "sample",
                "permission": "everyone",
                "actions": [{"type": "send", "response": "Hello {user}"}],
                "enabled": True,
            }
        )

        self.assertEqual(config["actions"], [{"type": "send", "response": "Hello {user}"}])

    def test_http_post_action_accepts_configured_url_and_json(self) -> None:
        action = {
            "type": "http_post",
            "url": "https://tetris.example.test/action",
            "body": '{"key":"{args}"}',
        }

        config = self.validate(
            {
                "name": "sample",
                "permission": "everyone",
                "actions": [action],
                "enabled": True,
            }
        )

        self.assertEqual(config["actions"], [action])

    def test_http_post_action_rejects_non_http_urls(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires an HTTP or HTTPS URL"):
            self.validate(
                {
                    "name": "sample",
                    "permission": "everyone",
                    "actions": [{"type": "http_post", "url": "ftp://example.test", "body": "{}"}],
                    "enabled": True,
                }
            )

    def test_http_post_action_rejects_invalid_json(self) -> None:
        with self.assertRaisesRegex(ValueError, "needs a valid JSON body"):
            self.validate(
                {
                    "name": "sample",
                    "permission": "everyone",
                    "actions": [{"type": "http_post", "url": "", "body": "{invalid"}],
                    "enabled": True,
                }
            )

    def test_legacy_response_field_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported fields: response"):
            self.validate(
                {
                    "name": "sample",
                    "response": "Hello",
                    "permission": "everyone",
                    "actions": [],
                    "enabled": True,
                }
            )

    def test_version_2_command_file_is_not_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "commands.json"
            path.write_text(json.dumps({"version": 2, "commands": []}), encoding="utf-8")
            with patch("commands_bot.bot.COMMANDS_FILE", path):
                with self.assertRaisesRegex(RuntimeError, "unsupported format"):
                    Bot._read_command_configs(SimpleNamespace())

    def test_command_without_reply_action_is_valid(self) -> None:
        config = self.validate(
            {"name": "sample", "permission": "everyone", "actions": [], "enabled": True}
        )

        self.assertEqual(config["actions"], [])

    def test_vips_permission_is_supported(self) -> None:
        config = self.validate(
            {"name": "sample", "permission": "vips", "actions": [], "enabled": True}
        )

        self.assertEqual(config["permission"], "vips")

    def test_broadcaster_permission_is_supported(self) -> None:
        config = self.validate(
            {"name": "sample", "permission": "broadcaster", "actions": [], "enabled": True}
        )

        self.assertEqual(config["permission"], "broadcaster")

    def test_unsupported_permission_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported permission setting"):
            self.validate(
                {"name": "sample", "permission": "unknown", "actions": [], "enabled": True}
            )

    def test_enabled_setting_must_be_boolean(self) -> None:
        with self.assertRaisesRegex(ValueError, "enabled setting must be a boolean"):
            self.validate(
                {"name": "sample", "permission": "everyone", "actions": [], "enabled": 0}
            )


class PermissionApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_permissions_endpoint_returns_editor_options(self) -> None:
        response = await Bot.get_permissions(SimpleNamespace(), SimpleNamespace())

        permissions = json.loads(response.text)
        self.assertEqual(
            [permission["value"] for permission in permissions],
            ["everyone", "broadcaster", "moderators", "vips"],
        )
        self.assertEqual(
            [permission["label"] for permission in permissions],
            ["Everyone", "Broadcaster", "Moderators", "VIPs or moderators"],
        )


class CommandPermissionTests(unittest.IsolatedAsyncioTestCase):
    def make_bot(self) -> SimpleNamespace:
        return SimpleNamespace(
            config_lock=asyncio.Lock(),
            command_config_by_name={
                "sample": {
                    "name": "sample",
                    "permission": "vips",
                    "actions": [{"type": "reply", "response": "Hello"}],
                    "enabled": True,
                }
            },
            state=SimpleNamespace(
                apply_actions=AsyncMock(return_value=({}, [ActionOutput("Hello", {}, "reply")]))
            ),
            _render_response=Bot._render_response,
        )

    def make_context(
        self,
        *,
        vip: bool,
        moderator: bool,
        broadcaster: bool = False,
        owner: bool = False,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            chatter=SimpleNamespace(
                vip=vip,
                moderator=moderator,
                id="broadcaster" if broadcaster else "viewer",
                name="Viewer",
            ),
            broadcaster=SimpleNamespace(id="broadcaster"),
            is_owner=lambda: owner,
            reply=AsyncMock(),
            send=AsyncMock(),
        )

    async def test_vip_permission_allows_moderators_without_vip_status(self) -> None:
        bot = self.make_bot()
        context = self.make_context(vip=False, moderator=True)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Hello")
        bot.state.apply_actions.assert_awaited_once_with(
            [{"type": "reply", "response": "Hello"}], user="Viewer", args=""
        )

    async def test_vip_permission_rejects_regular_users(self) -> None:
        bot = self.make_bot()
        context = self.make_context(vip=False, moderator=False)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Only channel VIPs or moderators can use this command.")
        bot.state.apply_actions.assert_not_awaited()

    async def test_vip_permission_allows_vips(self) -> None:
        bot = self.make_bot()
        context = self.make_context(vip=True, moderator=False)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Hello")
        bot.state.apply_actions.assert_awaited_once_with(
            [{"type": "reply", "response": "Hello"}], user="Viewer", args=""
        )

    async def test_broadcaster_permission_allows_channel_broadcaster(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["permission"] = "broadcaster"
        context = self.make_context(vip=False, moderator=False, broadcaster=True)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Hello")

    async def test_broadcaster_permission_rejects_moderators(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["permission"] = "broadcaster"
        context = self.make_context(vip=False, moderator=True)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Only the broadcaster can use this command.")
        bot.state.apply_actions.assert_not_awaited()

    async def test_broadcaster_permission_keeps_bot_owner_override(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["permission"] = "broadcaster"
        context = self.make_context(vip=False, moderator=False, owner=True)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Hello")

    async def test_command_without_reply_action_does_not_send_a_message(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["actions"] = []
        bot.state.apply_actions = AsyncMock(return_value=({}, []))
        context = self.make_context(vip=True, moderator=False)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_not_awaited()

    async def test_send_action_sends_without_replying(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["actions"] = [
            {"type": "send", "response": "Hello {user}"}
        ]
        bot.state.apply_actions = AsyncMock(
            return_value=({}, [ActionOutput("Hello {user}", {}, "send")])
        )
        context = self.make_context(vip=True, moderator=False)

        await Bot.invoke_command(bot, "sample", context, "")

        context.send.assert_awaited_once_with("Hello Viewer")
        context.reply.assert_not_awaited()

    async def test_append_action_requires_arguments_when_template_uses_args(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["actions"] = [
            {"type": "append", "variable": "notes", "value": "{args}"}
        ]
        context = self.make_context(vip=True, moderator=False)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with("Usage: !sample <text>")
        bot.state.apply_actions.assert_not_awaited()

    async def test_http_action_failure_is_reported_without_exposing_response_details(self) -> None:
        bot = self.make_bot()
        bot.command_config_by_name["sample"]["actions"] = [
            {"type": "http_post", "url": "http://localhost/action", "body": "{}"}
        ]
        bot.state.apply_actions = AsyncMock(
            side_effect=ActionExecutionError("HTTP POST request returned status 500.")
        )
        context = self.make_context(vip=True, moderator=False)

        await Bot.invoke_command(bot, "sample", context, "")

        context.reply.assert_awaited_once_with(
            "I couldn't complete that API action. Please try again."
        )


if __name__ == "__main__":
    unittest.main()
