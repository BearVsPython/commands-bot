import asyncio
import logging
from typing import TYPE_CHECKING

import asqlite
from twitchio import eventsub

from .bot import Bot
from .paths import TOKEN_DATABASE_FILE
from .settings import BOT_ID, LOGGER

if TYPE_CHECKING:
    import sqlite3


async def setup_database(
    db: asqlite.Pool,
) -> tuple[list[tuple[str, str]], list[eventsub.SubscriptionPayload]]:
    query = "CREATE TABLE IF NOT EXISTS tokens(user_id TEXT PRIMARY KEY, token TEXT NOT NULL, refresh TEXT NOT NULL)"
    async with db.acquire() as connection:
        await connection.execute(query)
        rows: list[sqlite3.Row] = await connection.fetchall("SELECT * from tokens")

        tokens: list[tuple[str, str]] = []
        subscriptions: list[eventsub.SubscriptionPayload] = []
        for row in rows:
            tokens.append((row["token"], row["refresh"]))
            if row["user_id"] != BOT_ID:
                subscriptions.append(
                    eventsub.ChatMessageSubscription(
                        broadcaster_user_id=row["user_id"],
                        user_id=BOT_ID,
                    )
                )

    return tokens, subscriptions


def main() -> None:
    import twitchio

    twitchio.utils.setup_logging(level=logging.INFO)

    async def runner() -> None:
        async with asqlite.create_pool(str(TOKEN_DATABASE_FILE)) as token_database:
            tokens, subscriptions = await setup_database(token_database)
            async with Bot(token_database=token_database, subs=subscriptions) as bot:
                for pair in tokens:
                    await bot.add_token(*pair)
                await bot.start(load_tokens=False)

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        LOGGER.warning("Shutting down due to KeyboardInterrupt")
