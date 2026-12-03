import logging
import os

from dotenv import load_dotenv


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
