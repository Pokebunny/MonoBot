"""The replay upload API that uploader/ posts to, and the token command.

POST /v1/replays  (Authorization: Bearer <token>, X-Replay-Name: <file name>,
body = the raw .SC2Replay) -> {"status", "server", "match", "reason"}.
GET /v1/me checks a token. Games land in upload_api.default_guild_id's
community unless Replays.route sends them elsewhere."""

import asyncio
import base64
import logging
import os
import urllib.parse
from types import SimpleNamespace
from typing import Literal

import discord
from aiohttp import web
from discord.ext import commands

logger = logging.getLogger(__name__)

# Past any real replay (they run 0.1-2 MB).
MAX_REPLAY_BYTES = 10 * 1024 * 1024
# sc2reader takes ~1-2s of CPU a replay; don't let a burst starve the bot.
MAX_CONCURRENT_PARSES = 2
BAD_TOKEN = {"error": "unknown token; get a new one with /uploader new"}
UPLOADER_DOWNLOAD = "https://raw.githubusercontent.com/Pokebunny/MonoBot/main/uploader/monobot_uploader.py"
# Built and released by .github/workflows/uploader-release.yml.
UPLOADER_APP = "https://github.com/Pokebunny/MonoBot/releases/latest/download/MonoBotUploader.exe"
UPLOADER_README = "https://github.com/Pokebunny/MonoBot/blob/main/uploader/README.md"


def setup_code(server: str, token: str) -> str:
    """Server and token as one paste for the uploader app; its
    monobot_uploader.parse_setup reads it."""
    return "MB1-" + base64.urlsafe_b64encode(f"{server} {token}".encode()).decode().rstrip("=")


def upload_community(client):
    guild_id = client.communities.config.upload_api.default_guild_id
    return client.communities.home if guild_id is None else client.communities.by_id(guild_id)


def make_app(client) -> web.Application:
    app = web.Application(client_max_size=MAX_REPLAY_BYTES)
    parses = asyncio.Semaphore(MAX_CONCURRENT_PARSES)

    def owner(request) -> str | None:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        return client.communities.home.store.upload_token_owner(token.strip())

    async def uploader(discord_id: str):
        user = client.get_user(int(discord_id))
        if user is None:
            try:
                user = await client.fetch_user(int(discord_id))
            except discord.HTTPException:
                user = SimpleNamespace(id=int(discord_id), display_name=discord_id)
        return user

    async def me(request):
        discord_id = owner(request)
        if discord_id is None:
            return web.json_response(BAD_TOKEN, status=401)
        return web.json_response({"user": (await uploader(discord_id)).display_name})

    async def upload(request):
        discord_id = owner(request)
        if discord_id is None:
            return web.json_response(BAD_TOKEN, status=401)
        if not client.is_ready():
            return web.json_response({"error": "the bot is starting; try again shortly"}, status=503)
        # URL-encoded: headers are latin-1, SC2 names needn't be.
        name = os.path.basename(urllib.parse.unquote(request.headers.get("X-Replay-Name", ""))) or "upload.SC2Replay"
        if not name.lower().endswith(".sc2replay"):
            return web.json_response({"error": "send a .SC2Replay file"}, status=400)
        data = await request.read()
        if not data:
            return web.json_response({"error": "empty body"}, status=400)
        community = upload_community(client)
        replays = client.get_cog("Replays")
        if community is None or replays is None:
            return web.json_response({"error": "uploads aren't set up on this bot"}, status=503)
        async with parses:
            outcome = await replays.at(community).api_upload(name, data, await uploader(discord_id))
        guild = client.get_guild(outcome.community.guild_id) if outcome.community.guild_id else None
        return web.json_response(
            {
                "status": outcome.status,
                "server": guild.name if guild else None,
                "match": outcome.match_number,
                "reason": outcome.reason,
            }
        )

    app.router.add_get("/v1/me", me)
    app.router.add_post("/v1/replays", upload)
    return app


class Uploads(commands.Cog):
    def __init__(self, client):
        self.client = client
        self.runner: web.AppRunner | None = None

    async def cog_load(self):
        config = self.client.communities.config.upload_api
        if config.port is None:
            return
        if upload_community(self.client) is None:
            logger.warning("upload_api.default_guild_id %s isn't a community; API off", config.default_guild_id)
            return
        self.runner = web.AppRunner(make_app(self.client), access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, config.host, config.port).start()
        logger.info("Replay upload API listening on %s:%s", config.host, config.port)

    async def cog_unload(self):
        if self.runner is not None:
            await self.runner.cleanup()

    @commands.hybrid_command(
        aliases=["uploadtoken"],
        help="set up the automatic replay uploader; `new` replaces your token (sent privately)",
    )
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def uploader(self, ctx, action: Literal["new", "revoke"] | None = None):
        store = self.client.communities.home.store
        uid = str(ctx.author.id)
        if action == "revoke":
            revoked = store.revoke_upload_token(uid)
            await ctx.send("Your upload token is revoked." if revoked else "You don't have an upload token.")
            return
        config = self.client.communities.config.upload_api
        if config.port is None:
            await ctx.send("The replay upload API isn't turned on for this bot.")
            return
        downloads = (
            f"Windows app: <{UPLOADER_APP}>\n"
            f"Python script, for Mac (right-click → Save link as): <{UPLOADER_DOWNLOAD}>\n"
            f"Setup help: <{UPLOADER_README}>\n"
        )
        # Tokens are stored hashed, so an existing one can't be shown again;
        # replacing it unasked would break the uploader already running on it.
        if action is None and store.has_upload_token(uid):
            await ctx.send(
                "You already have an uploader token, and the uploader saved it: the Windows app is in your "
                "tray and starts with Windows; with the script, `python monobot_uploader.py` in its folder "
                "is all you need.\n"
                + downloads
                + "New computer or lost it? `/uploader new` makes a fresh one (the old one stops working).",
                ephemeral=True,
            )
            return
        token = store.new_upload_token(uid)
        if config.public_url:
            setup = (
                "Your uploader setup code (keep it private; it replaces any earlier one):\n"
                f"```\n{setup_code(config.public_url, token)}\n```"
                "**Windows:** run the app and paste the code. If Windows says it protected your PC, click "
                "**More info → Run anyway**. It sits in the tray, starts with Windows and updates itself.\n"
                "**Mac / Python:** run this in the script's folder:\n"
                f"```\npython monobot_uploader.py --server {config.public_url} --token {token}\n```"
            )
        else:
            setup = (
                "Your uploader token (keep it private; it replaces any earlier one):\n"
                f"```\npython monobot_uploader.py --server <ask an admin for the server address> --token {token}\n```"
            )
        text = setup + downloads + "`/uploader revoke` turns the token off."
        if ctx.interaction is not None:
            await ctx.send(text, ephemeral=True)
            return
        try:
            await ctx.author.send(text)
        except discord.Forbidden:
            store.revoke_upload_token(uid)
            await ctx.send("I couldn't DM you. Use `/uploader new` instead, or open your DMs.")
            return
        if ctx.guild is not None:
            await ctx.send("Sent you a DM with your upload token.")


async def setup(client):
    await client.add_cog(Uploads(client))
