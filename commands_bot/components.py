from __future__ import annotations

from typing import TYPE_CHECKING

import twitchio
from twitchio.ext import commands

if TYPE_CHECKING:
    from .bot import Bot


class MyComponent(commands.Component):
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    @commands.Component.listener()
    async def event_message(self, payload: twitchio.ChatMessage) -> None:
        print(f"[{payload.broadcaster.name}] - {payload.chatter.name}: {payload.text}")

    @commands.command(name="commands")
    async def list_commands(self, ctx: commands.Context) -> None:
        """List the bot's available commands."""
        command_list = sorted(self.bot.commands.keys())
        await ctx.reply(f"Commands: {' | '.join(command_list)}")
