import asyncio
import logging
import os
import random
from pathlib import Path
from typing import TYPE_CHECKING

import asqlite

import twitchio
from dotenv import load_dotenv
from twitchio import eventsub
from twitchio.ext import commands
from twitchio import eventsub, web

if TYPE_CHECKING:
    import sqlite3

load_dotenv()

LOGGER = logging.getLogger("Bot")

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

    @commands.command(name="hi")
    async def hi(self, ctx: commands.Context) -> None:
        """Command that replies to the invoker with Hi <name>!

        !hi
        """
        await ctx.reply(f"Hi {ctx.chatter}!")

    @commands.command(name="say")
    async def say(self, ctx: commands.Context, *, message: str) -> None:
        """Command which repeats what the invoker sends.

        !say <message>
        """
        await ctx.send(message)

    @commands.command(name="drink")
    async def drink(self, ctx: commands.Context) -> None:
        """Command that replies to the invoker with a drink message.

        !drink
        """
        await ctx.reply(f"I hate you {ctx.chatter}!")

    @commands.command(name="pregnant")
    async def pregnant(self, ctx: commands.Context) -> None:
        """Command that replies to the invoker with a pregnant message.

        !pregnant
        """
        await ctx.reply("Common misconception, but Bjorn is not pregnant")

    @commands.command(name="gregnant")
    async def gregnant(self, ctx: commands.Context) -> None:
        """Command that replies to the invoker with a gregnant message.

        !gregnant
        """
        await ctx.reply("Did you mean '!pregnant'?")
    
    @commands.command(name="chug")
    async def chug(self, ctx: commands.Context) -> None:
        """Command that replies to the invoker with a chug message.

        !chug
        """
        await ctx.reply("No, im not chugging sparkling water for free.")

    @commands.command(name="guzzle")
    async def guzzle(self, ctx: commands.Context) -> None:
        """Command that replies to the invoker with a guzzle message.

        !guzzle
        """
        await ctx.reply("No, im not chugging sparkling water for free.")

    @commands.command(name="commands")
    async def list_commands(self, ctx: commands.Context) -> None:
        """Command that lists all available commands.

        !commands
        """
        command_list = sorted(self.bot.commands.keys())
        await ctx.reply(f"Commands: {' | '.join(command_list)}")

    @commands.command(name="tetris")
    async def tetris(self, ctx: commands.Context) -> None:
        """Command to control the game of tetris.

        !tetris
        """
        await ctx.reply("Coming Soon™.")

    @commands.command(name="play")
    async def play(self, ctx: commands.Context) -> None:
        """Command to start a game.
        
        !play
        """
        await ctx.reply("Coming Soon™.")

    @commands.command(name="washed")
    async def washed(self, ctx: commands.Context) -> None:
        """Command that says how washed I am

        !washed
        """
        await ctx.reply("Bjorn is very good at gaming.")

    @commands.command(name="missed")
    async def missed(self, ctx: commands.Context) -> None:
        """Command that says how washed I am

        !washed
        """
        await ctx.reply("Bjorn has missed [number] shots. (yes this is working correctly i just dont have a persistant counter yet)")

    @commands.command(name="adhd")
    async def adhd(self, ctx: commands.Context) -> None:
        """Command that ...

        !adhd
        """
        await ctx.reply("I forgot...")

    @commands.command(name="duedate")
    async def duedate(self, ctx: commands.Context) -> None:
        """Command that ...

        !adhd
        """
        await ctx.reply("Wednesday, August 4, 2027")

    @commands.command(name="lore")
    async def lore(self, ctx: commands.Context) -> None:
        """Command that gives lore

        !lore
        """
        await ctx.reply("Bjorn is, in fact, pregnant.")

    @commands.command(name="poopchecker")
    async def poopchecker(self, ctx: commands.Context) -> None:
        """Command that replies with a link for proof

        !poopchecker
        """
        await ctx.reply("https://www.youtube.com/shorts/lI3FORtdf7o")

    @commands.command(name="chud")
    async def chud(self, ctx: commands.Context) -> None:
        """Command that shares how much of a chud I am
        
        !chud
        """
        await ctx.reply("I have over 735 hours in tyr.")

    @commands.command(name="lurk")
    async def lurk(self, ctx: commands.Context) -> None:
        """Command that
        
        !lurk
        """
        await ctx.reply("I'm lurking...")

    @commands.command(name="kermegnant")
    async def kermegnant(self, ctx: commands.Context) -> None:
        """Command that
        
        !kermegnant
        """
        await ctx.reply("Bjorn can do a very good impression of Kermit the Frog.")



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
