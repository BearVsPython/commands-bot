import asyncio
from copy import deepcopy
import json
import re
from typing import TypedDict

import asqlite
from aiohttp import web as aiohttp_web
import twitchio
from twitchio import eventsub, web
from twitchio.ext import commands

from .actions import (
    ACTION_REGISTRY,
    STATE_REFERENCE_PATTERN,
    ActionExecutionError,
    validate_template,
)
from .components import MyComponent
from .paths import COMMANDS_FILE, COMMANDS_PAGE, STATE_FILE, STATIC_DIRECTORY
from .settings import BOT_ID, CLIENT_ID, CLIENT_SECRET, LOGGER, OWNER_ID
from .state import PersistentState, validate_state_values, write_json_atomically

COMMAND_NAME_PATTERN = re.compile(r"^[a-z0-9_]{1,25}$")


class CommandConfig(TypedDict):
    name: str
    permission: str
    actions: list[dict[str, object]]
    enabled: bool


class PermissionDefinition(TypedDict):
    value: str
    label: str
    description: str


COMMAND_PERMISSIONS: tuple[PermissionDefinition, ...] = (
    {
        "value": "everyone",
        "label": "Everyone",
        "description": "Anyone can use this command.",
    },
    {
        "value": "broadcaster",
        "label": "Broadcaster",
        "description": "Only the channel broadcaster and bot owner can use this command.",
    },
    {
        "value": "moderators",
        "label": "Moderators",
        "description": "Channel moderators, broadcaster, and bot owner can use this command.",
    },
    {
        "value": "vips",
        "label": "VIPs or moderators",
        "description": "Channel VIPs, moderators, broadcaster, and bot owner can use this command.",
    },
)
PERMISSION_VALUES = frozenset(permission["value"] for permission in COMMAND_PERMISSIONS)


DEFAULT_COMMANDS: list[CommandConfig] = [
    {
        "name": "hi",
        "permission": "everyone",
        "actions": [{"type": "reply", "response": "Hi {user}!"}],
        "enabled": True,
    },
    {
        "name": "adhd",
        "permission": "everyone",
        "actions": [{"type": "reply", "response": "I forgot..."}],
        "enabled": True,
    },
    {
        "name": "lurk",
        "permission": "everyone",
        "actions": [{"type": "reply", "response": "{user} is lurking..."}],
        "enabled": True,
    },
    {
        "name": "note",
        "permission": "moderators",
        "actions": [
            {"type": "append", "variable": "notes", "value": "{args}"},
            {"type": "reply", "response": "Note added to the list."},
        ],
        "enabled": True,
    },
    {
        "name": "notes",
        "permission": "moderators",
        "actions": [
            {"type": "reply", "response": "Notes: {state.notes}"},
        ],
        "enabled": True,
    },
    {
        "name": "so",
        "permission": "moderators",
        "actions": [
            {"type": "reply", "response": "Shoutout to {args}! Check them out at https://twitch.tv/{args}"},
        ],
        "enabled": False,
    }
]


class Bot(commands.AutoBot):
    def __init__(self, *, token_database: asqlite.Pool, subs: list[eventsub.SubscriptionPayload]) -> None:
        self.token_database = token_database
        self.command_configs: list[CommandConfig] = []
        self.command_config_by_name: dict[str, CommandConfig] = {}
        self.dynamic_command_names: set[str] = set()
        self._reserved_command_names: set[str] = set()
        self.config_lock = asyncio.Lock()
        self.state = PersistentState(STATE_FILE)

        super().__init__(
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            bot_id=BOT_ID,
            owner_id=OWNER_ID,
            prefix="!",
            subscriptions=subs,
            force_subscribe=True,
            adapter=web.AiohttpAdapter(port=9000)
        )

    async def setup_hook(self) -> None:
        await self.add_component(MyComponent(self))
        self._reserved_command_names = set(self.commands)
        self.command_configs = self._read_command_configs()
        self.command_config_by_name = {
            config["name"]: config
            for config in self.command_configs
        }
        self._register_dynamic_commands()

        adapter = self._adapter
        if not isinstance(adapter, web.AiohttpAdapter):
            raise RuntimeError("The command editor requires TwitchIO's AiohttpAdapter.")
        adapter.router.add_get("/", self.commands_page)
        adapter.router.add_get("/api/commands", self.get_commands)
        adapter.router.add_put("/api/commands", self.save_commands)
        adapter.router.add_get("/api/action-types", self.get_action_types)
        adapter.router.add_get("/api/permissions", self.get_permissions)
        adapter.router.add_get("/api/state", self.get_state)
        adapter.router.add_put("/api/state", self.save_state)
        adapter.router.add_static("/static/", path=STATIC_DIRECTORY)

    @staticmethod
    def _validate_template(template: str, *, allowed_fields: set[str]) -> None:
        validate_template(template, allowed_fields=allowed_fields)

    def _validate_command_configs(
        self,
        data: object,
        state_values: dict[str, object],
    ) -> list[CommandConfig]:
        if not isinstance(data, list):
            raise ValueError("Commands must be a list.")

        configs: list[CommandConfig] = []
        command_names: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("Each command must be an object.")
            required_fields = {"name", "permission", "actions", "enabled"}
            missing_fields = required_fields - set(item)
            if missing_fields:
                raise ValueError(f"Command object is missing fields: {', '.join(sorted(missing_fields))}.")
            unsupported_fields = set(item) - required_fields
            name = item.get("name")
            permission = item["permission"]
            raw_actions = item["actions"]
            enabled = item["enabled"]
            if not isinstance(name, str) or not COMMAND_NAME_PATTERN.fullmatch(name):
                raise ValueError("Command names must be 1-25 lowercase letters, numbers, or underscores.")
            if unsupported_fields:
                raise ValueError(
                    f"Command !{name} has unsupported fields: {', '.join(sorted(unsupported_fields))}."
                )
            if name in command_names:
                raise ValueError(f"Command !{name} is listed more than once.")
            if name in self._reserved_command_names:
                raise ValueError(f"Command !{name} is reserved for a built-in command.")
            if not isinstance(permission, str) or permission not in PERMISSION_VALUES:
                raise ValueError(f"Command !{name} has an unsupported permission setting.")
            if not isinstance(enabled, bool):
                raise ValueError(f"Command !{name} enabled setting must be a boolean.")
            if not isinstance(raw_actions, list):
                raise ValueError(f"Command !{name} actions must be a list.")

            actions: list[dict[str, object]] = []
            for action in raw_actions:
                if not isinstance(action, dict):
                    raise ValueError(f"Command !{name} has an invalid action.")
                action_type = action.get("type")
                action_class = ACTION_REGISTRY.get(action_type) if isinstance(action_type, str) else None
                if action_class is None:
                    raise ValueError(f"Command !{name} uses an unsupported action.")
                actions.append(
                    action_class.validate(
                        action,
                        command_name=name,
                        state_values=state_values,
                    )
                )

            command_names.add(name)
            configs.append(
                {
                    "name": name,
                    "permission": permission,
                    "actions": actions,
                    "enabled": enabled,
                }
            )
        return configs

    def _read_command_configs(self) -> list[CommandConfig]:
        try:
            data = json.loads(COMMANDS_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {"version": 3, "commands": deepcopy(DEFAULT_COMMANDS)}
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise RuntimeError(f"Could not load commands from {COMMANDS_FILE}: {error}") from error

        if not isinstance(data, dict) or data.get("version") != 3:
            raise RuntimeError(f"Could not load commands from {COMMANDS_FILE}: unsupported format.")
        data = data.get("commands")

        try:
            return self._validate_command_configs(data, self.state.values)
        except ValueError as error:
            raise RuntimeError(f"Command configuration in {COMMANDS_FILE} is invalid: {error}") from error

    def _register_dynamic_commands(self) -> None:
        for name in self.dynamic_command_names:
            self.remove_command(name)
        self.dynamic_command_names.clear()

        def create_callback(command_name: str):
            async def reply(ctx: commands.Context, *, args: str = "") -> None:
                await self.invoke_command(command_name, ctx, args.strip())

            return reply

        for config in self.command_configs:
            if not config["enabled"]:
                continue
            name = config["name"]
            self.add_command(commands.command(name=name)(create_callback(name)))
            self.dynamic_command_names.add(name)

    @staticmethod
    def _render_response(
        template: str,
        state_values: dict[str, object],
        *,
        user: str,
        args: str,
    ) -> str:
        def replace_state_reference(match: re.Match[str]) -> str:
            state_value = state_values[match.group(1)]
            value = (
                ", ".join(str(item) for item in state_value)
                if isinstance(state_value, list)
                else str(state_value)
            )
            return value.replace("{", "{{").replace("}", "}}")

        template = STATE_REFERENCE_PATTERN.sub(replace_state_reference, template)
        return template.format(user=user, args=args)[:450]

    async def invoke_command(self, name: str, ctx: commands.Context, args: str) -> None:
        responses: list[tuple[str, bool]] = []
        async with self.config_lock:
            config = self.command_config_by_name[name]
            if not config["enabled"]:
                return
            is_broadcaster = ctx.chatter.id == ctx.broadcaster.id
            is_owner = ctx.is_owner()
            is_moderator = ctx.chatter.moderator or is_broadcaster or is_owner
            is_vip = ctx.chatter.vip
            if config["permission"] == "broadcaster" and not (is_broadcaster or is_owner):
                responses.append(("Only the broadcaster can use this command.", True))
            elif config["permission"] == "moderators" and not is_moderator:
                responses.append(("Only channel moderators can use this command.", True))
            elif config["permission"] == "vips" and not (is_vip or is_moderator):
                responses.append(("Only channel VIPs or moderators can use this command.", True))
            elif any(
                ACTION_REGISTRY[action["type"]].requires_arguments(action)
                for action in config["actions"]
            ) and not args:
                responses.append((f"Usage: !{name} <text>", True))
            else:
                try:
                    _, action_outputs = await self.state.apply_actions(
                        config["actions"],
                        user=ctx.chatter.name or "",
                        args=args,
                    )
                except OSError:
                    LOGGER.exception("Failed to save state after executing !%s", name)
                except ActionExecutionError as error:
                    LOGGER.warning("API action failed for !%s: %s", name, error)
                else:
                    user = ctx.chatter.name or ""
                    responses.extend(
                        (
                            self._render_response(
                                output.template,
                                output.state_values,
                                user=user,
                                args=args,
                            ),
                            output.destination == "reply",
                        )
                        for output in action_outputs
                    )
        for response, is_reply in responses:
            if is_reply:
                await ctx.reply(response)
            else:
                await ctx.send(response)

    async def commands_page(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        return aiohttp_web.FileResponse(COMMANDS_PAGE)

    async def get_commands(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        return aiohttp_web.json_response(self.command_configs)

    async def get_action_types(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        return aiohttp_web.json_response(
            [action_class.editor_schema() for action_class in ACTION_REGISTRY.values()]
        )

    async def get_permissions(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        return aiohttp_web.json_response(
            [dict(permission) for permission in COMMAND_PERMISSIONS]
        )

    async def get_state(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        return aiohttp_web.json_response(self.state.values)

    async def save_commands(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        try:
            data = json.loads(await request.text())
        except ValueError as error:
            return aiohttp_web.json_response({"error": str(error)}, status=400)

        async with self.config_lock:
            try:
                configs = self._validate_command_configs(data, self.state.values)
            except ValueError as error:
                return aiohttp_web.json_response({"error": str(error)}, status=400)

            try:
                write_json_atomically(COMMANDS_FILE, {"version": 3, "commands": configs})
            except (OSError, ValueError):
                return aiohttp_web.json_response({"error": "Could not save commands."}, status=500)

            self.command_configs = configs
            self.command_config_by_name = {config["name"]: config for config in configs}
            self._register_dynamic_commands()

        return aiohttp_web.json_response({"saved": len(configs)})

    async def save_state(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        try:
            values = validate_state_values(json.loads(await request.text()))
        except ValueError as error:
            return aiohttp_web.json_response({"error": str(error)}, status=400)

        async with self.config_lock:
            try:
                self._validate_command_configs(self.command_configs, values)
            except ValueError as error:
                return aiohttp_web.json_response({"error": str(error)}, status=400)

            try:
                await self.state.replace(values)
            except (OSError, ValueError):
                return aiohttp_web.json_response({"error": "Could not save state."}, status=500)

        return aiohttp_web.json_response({"saved": len(values)})

    async def event_oauth_authorized(self, payload: twitchio.authentication.UserTokenPayload) -> None:
        await self.add_token(payload.access_token, payload.refresh_token)

        if not payload.user_id:
            return

        if payload.user_id == self.bot_id:
            # We usually don't want subscribe to events on the bots channel...
            return

        # A list of subscriptions we would like to make to the newly authorized channel...
        subs: list[eventsub.SubscriptionPayload] = [
            eventsub.ChatMessageSubscription(broadcaster_user_id=payload.user_id, user_id=self.bot_id),
        ]

        resp: twitchio.MultiSubscribePayload = await self.multi_subscribe(subs)
        if resp.errors:
            LOGGER.warning("Failed to subscribe to: %r, for user: %s", resp.errors, payload.user_id)

    async def add_token(self, token: str, refresh: str) -> twitchio.authentication.ValidateTokenPayload:
        # Make sure to call super() as it will add the tokens interally and return us some data...
        resp: twitchio.authentication.ValidateTokenPayload = await super().add_token(token, refresh)

        # Store our tokens in a simple SQLite Database when they are authorized...
        query = """
        INSERT INTO tokens (user_id, token, refresh)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id)
        DO UPDATE SET
            token = excluded.token,
            refresh = excluded.refresh;
        """

        async with self.token_database.acquire() as connection:
            await connection.execute(query, (resp.user_id, token, refresh))

        LOGGER.info("Added token to the database for user: %s", resp.user_id)
        return resp

    async def event_ready(self) -> None:
        LOGGER.info("Successfully logged in as: %s", self.bot_id)


