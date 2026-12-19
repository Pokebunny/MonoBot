# file: MonoBot.py

import logging
import os

import converters
import discord
from community import Communities, NotACommunity
from context import MonoContext
from discord.ext import commands
from dotenv import load_dotenv
from resources.config import CONFIG
from services import achievements

logger = logging.getLogger(__name__)

load_dotenv()
converters.install()  # member names match regardless of case
token = os.getenv("BOT_TOKEN")

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

cog_files = [
    "misc",
    "identity",
    "replays",
    "uploads",
    "leaderboard",
    "recap",
    "matchmaking",
]


class MonoBot(commands.Bot):
    async def setup_hook(self):
        # Before the cogs: every one of them reads its server's community.
        self.communities = Communities(CONFIG)
        for community in self.communities.all():
            # First run over an existing history: grant the career backfill
            # silently so the first upload doesn't announce years of badges.
            achievements.ensure_seeded(community.store, community.achievements)
        logger.info("Serving %d communities", len(self.communities.all()))
        for cog in cog_files:
            await self.load_extension("cogs." + cog)
            logger.info("%s cog loaded", cog)

    async def get_context(self, origin, *, cls=MonoContext):
        # Route both prefix and hybrid-slash invocations through MonoContext so
        # the slash-is-ephemeral policy applies everywhere ctx.send is called.
        return await super().get_context(origin, cls=cls)


bot = MonoBot(command_prefix="!", intents=intents, case_insensitive=True)


@bot.event
async def on_ready():
    logger.info("%s has connected to Discord!", bot.user)
    # Config mistakes are silent otherwise: replays in an unseen channel
    # just never arrive.
    for community in bot.communities.all():
        for problem in community.config_problems(bot):
            logger.warning("Config for community %s: %s", community.guild_id, problem)
        community.refresh()  # build the stats now, not on the first command


@bot.before_invoke
async def defer_slash(ctx):
    # Runs after checks and cooldowns, so their errors still answer the
    # interaction directly (and privately) from on_command_error.
    await ctx.defer_slash()


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return

    logger.warning("Command error in %s: %s", ctx.command, error)

    if isinstance(error, (commands.CommandOnCooldown, commands.MissingRole, NotACommunity)):
        # Only the person who tripped it needs to know. Ephemeral only takes
        # on a slash invocation; a text command still replies in the channel.
        embed = discord.Embed(title=str(error), color=0xEA7D07)
        await ctx.send(embed=embed, ephemeral=True)
    else:
        embed = discord.Embed(title="Something went wrong!", color=0xEA7D07)
        embed.add_field(name="Error:", value=str(error), inline=True)
        await ctx.send(embed=embed)


if __name__ == "__main__":
    # root_logger=True lets discord.py configure the root logger so our own
    # module loggers are emitted, not just discord's.
    bot.run(token, root_logger=True)
