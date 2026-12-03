import asyncio
import json
import logging
import os
import random
import re
import string
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

import asqlite
from aiohttp import web as aiohttp_web

import twitchio
from dotenv import load_dotenv
from twitchio import eventsub
from twitchio.ext import commands
from twitchio import eventsub, web

if TYPE_CHECKING:
    import sqlite3

load_dotenv()

LOGGER = logging.getLogger("Bot")
COMMANDS_FILE = Path(__file__).with_name("commands.json")
COMMAND_NAME_PATTERN = re.compile(r"^[a-z0-9_]{1,25}$")
COMMAND_FIELDS = {"user", "args"}

def setting(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing {name} in .env")
    return value


CLIENT_ID = setting("TWITCH_CLIENT_ID")
CLIENT_SECRET = setting("TWITCH_CLIENT_SECRET")
BOT_ID = setting("TWITCH_BOT_ID")
OWNER_ID = setting("TWITCH_OWNER_ID")

class Bot(commands.AutoBot):
    def __init__(self, *, token_database: asqlite.Pool, subs: list[eventsub.SubscriptionPayload]) -> None:
        self.token_database = token_database
        self.command_replies: dict[str, str] = {}
        self.dynamic_command_names: set[str] = set()
        self._reserved_command_names: set[str] = set()
        self.command_save_lock = asyncio.Lock()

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
        self.command_replies = self._read_command_replies()
        self._register_dynamic_commands()

        adapter = self._adapter
        if not isinstance(adapter, web.AiohttpAdapter):
            raise RuntimeError("The command editor requires TwitchIO's AiohttpAdapter.")
        adapter.router.add_get("/", self.commands_page)
        adapter.router.add_get("/api/commands", self.get_commands)
        adapter.router.add_put("/api/commands", self.save_commands)

    @staticmethod
    def _validate_command_replies(data: object) -> dict[str, str]:
        if not isinstance(data, list):
            raise ValueError("Commands must be provided as a list.")

        commands_by_name: dict[str, str] = {}
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("Each command must have a name and response.")
            name = item.get("name")
            response = item.get("response")
            if not isinstance(name, str) or not COMMAND_NAME_PATTERN.fullmatch(name):
                raise ValueError("Command names must be 1-25 lowercase letters, numbers, or underscores.")
            if not isinstance(response, str) or not response.strip() or len(response) > 450:
                raise ValueError(f"Command !{name} needs a response of 1-450 characters.")
            if name in commands_by_name:
                raise ValueError(f"Command !{name} is listed more than once.")

            try:
                fields: set[str] = set()
                for _, field_name, format_spec, conversion in string.Formatter().parse(response):
                    if field_name is None:
                        continue
                    if format_spec or conversion:
                        raise ValueError
                    fields.add(field_name)
            except ValueError as error:
                raise ValueError(f"Command !{name} has invalid response formatting.") from error
            if fields - COMMAND_FIELDS:
                raise ValueError(f"Command !{name} may only use {{user}} and {{args}}.")

            commands_by_name[name] = response
        return commands_by_name

    def _read_command_replies(self) -> dict[str, str]:
        try:
            data = json.loads(COMMANDS_FILE.read_text(encoding="utf-8"))
            replies = self._validate_command_replies(data)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise RuntimeError(f"Could not load {COMMANDS_FILE}: {error}") from error

        conflicts = replies.keys() & self._reserved_command_names
        if conflicts:
            names = ", ".join(f"!{name}" for name in sorted(conflicts))
            raise RuntimeError(f"{COMMANDS_FILE} contains built-in command names: {names}")
        return replies

    def _register_dynamic_commands(self) -> None:
        for name in self.dynamic_command_names:
            self.remove_command(name)
        self.dynamic_command_names.clear()

        def create_callback(command_name: str):
            async def reply(ctx: commands.Context, *, args: str = "") -> None:
                text = self.command_replies[command_name].format(
                    user=ctx.chatter.name,
                    args=args.strip(),
                )
                await ctx.reply(text)

            return reply

        for name in self.command_replies:
            self.add_command(commands.command(name=name)(create_callback(name)))
            self.dynamic_command_names.add(name)

    async def commands_page(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        return aiohttp_web.FileResponse(Path(__file__).with_name("commands.html"))

    async def get_commands(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        commands_data = [
            {"name": name, "response": response}
            for name, response in sorted(self.command_replies.items())
        ]
        return aiohttp_web.json_response(commands_data)

    async def save_commands(self, request: aiohttp_web.Request) -> aiohttp_web.Response:
        try:
            data = json.loads(await request.text())
            replies = self._validate_command_replies(data)
        except (ValueError, json.JSONDecodeError) as error:
            return aiohttp_web.json_response({"error": str(error)}, status=400)

        conflicts = replies.keys() & self._reserved_command_names
        if conflicts:
            names = ", ".join(f"!{name}" for name in sorted(conflicts))
            return aiohttp_web.json_response(
                {"error": f"These names belong to built-in commands: {names}"},
                status=400,
            )

        async with self.command_save_lock:
            temporary_path: Path | None = None
            try:
                with NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=COMMANDS_FILE.parent,
                    delete=False,
                ) as temporary_file:
                    json.dump(
                        [{"name": name, "response": response} for name, response in replies.items()],
                        temporary_file,
                        ensure_ascii=False,
                        indent=2,
                    )
                    temporary_file.write("\n")
                    temporary_path = Path(temporary_file.name)
                temporary_path.replace(COMMANDS_FILE)
            except OSError:
                LOGGER.exception("Failed to save command replies to %s", COMMANDS_FILE)
                if temporary_path is not None:
                    try:
                        temporary_path.unlink(missing_ok=True)
                    except OSError:
                        LOGGER.exception("Failed to remove temporary command file %s", temporary_path)
                return aiohttp_web.json_response({"error": "Could not save commands."}, status=500)

            self.command_replies = replies
            self._register_dynamic_commands()

        return aiohttp_web.json_response({"saved": len(replies)})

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


class MyComponent(commands.Component):
    # An example of a Component with some simple commands and listeners
    # You can use Components within modules for a more organized codebase and hot-reloading.

    def __init__(self, bot: Bot) -> None:
        # Passing args is not required...
        # We pass bot here as an example...
        self.bot = bot

    # An example of listening to an event
    # We use a listener in our Component to display the messages received.
    @commands.Component.listener()
    async def event_message(self, payload: twitchio.ChatMessage) -> None:
        print(f"[{payload.broadcaster.name}] - {payload.chatter.name}: {payload.text}")

    @commands.command(name="say")
    async def say(self, ctx: commands.Context, *, message: str) -> None:
        """Command which repeats what the invoker sends.

        !say <message>
        """
        await ctx.send(message)

    @commands.command(name="commands")
    async def list_commands(self, ctx: commands.Context) -> None:
        """Command that lists all available commands.

        !commands
        """
        command_list = sorted(self.bot.commands.keys())
        await ctx.reply(f"Commands: {' | '.join(command_list)}")

async def setup_database(db: asqlite.Pool) -> tuple[list[tuple[str, str]], list[eventsub.SubscriptionPayload]]:
    # Create our token table, if it doesn't exist..
    # You should add the created files to .gitignore or potentially store them somewhere safer
    # This is just for example purposes...

    query = """CREATE TABLE IF NOT EXISTS tokens(user_id TEXT PRIMARY KEY, token TEXT NOT NULL, refresh TEXT NOT NULL)"""
    async with db.acquire() as connection:
        await connection.execute(query)

        # Fetch any existing tokens...
        rows: list[sqlite3.Row] = await connection.fetchall("""SELECT * from tokens""")

        tokens: list[tuple[str, str]] = []
        subs: list[eventsub.SubscriptionPayload] = []

        for row in rows:
            tokens.append((row["token"], row["refresh"]))

            if row["user_id"] == BOT_ID:
                continue

            subs.extend([eventsub.ChatMessageSubscription(broadcaster_user_id=row["user_id"], user_id=BOT_ID)])

    return tokens, subs


# Our main entry point for our Bot
# Best to setup_logging here, before anything starts
def main() -> None:
    twitchio.utils.setup_logging(level=logging.INFO)
    async def runner() -> None:
        async with asqlite.create_pool("tokens.db") as tdb:
            tokens, subs = await setup_database(tdb)

            async with Bot(token_database=tdb, subs=subs) as bot:
                for pair in tokens:
                    await bot.add_token(*pair)

                await bot.start(load_tokens=False)

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        LOGGER.warning("Shutting down due to KeyboardInterrupt")


if __name__ == "__main__":
    main()
