"""Entry point. Run with: python main.py"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

import discord
from discord import app_commands
from discord.ext import commands

from core import health
from core.config import CFG
from core.ollama_client import OLLAMA
from core.store import STORE

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("bot")

# Liveness label read by core.health's heartbeat task (see core/health.py).
# The container healthcheck reports this string, so it shows where startup is
# stuck when the bot is not connected.
HEARTBEAT = {"state": "starting"}


def build_bot() -> commands.Bot:
    intents = discord.Intents.default()
    intents.message_content = True   # privileged — read message text
    intents.members = True           # privileged — see member joins/profile
    intents.presences = True         # privileged — read online/idle/offline status
    intents.guilds = True

    bot = commands.Bot(
        command_prefix=CFG.command_prefix or (),
        intents=intents,
        help_command=None,
    )

    synced_commands = False

    @bot.event
    async def on_ready() -> None:
        nonlocal synced_commands
        log.info("logged in as %s (id=%s)", bot.user, bot.user.id if bot.user else "?")
        if not synced_commands:
            if CFG.guild_id:
                # Extension setup registers global definitions locally. Copy them
                # to the configured guild, then remove stale remote globals.
                # On a sync retry the definitions already live in the guild tree.
                scope = discord.Object(id=CFG.guild_id)
                if bot.tree.get_commands():
                    bot.tree.copy_global_to(guild=scope)
                    bot.tree.clear_commands(guild=None)
                await bot.tree.sync()
                synced = await bot.tree.sync(guild=scope)
                log.info("synced %d application commands for guild", len(synced))
            else:
                synced = await bot.tree.sync()
                log.info("synced %d application commands globally", len(synced))
            synced_commands = True
        HEARTBEAT["state"] = "gateway_connected"
        log.info("mode=%s", CFG.mode)
        healthy = await OLLAMA.health()
        if not healthy:
            log.warning("%s at %s is NOT reachable. Rule-based moderation only.",
                        CFG.backend, CFG.llm_url)
        else:
            log.info("%s reachable. Using model '%s'.", CFG.backend, CFG.model)

    @bot.event
    async def on_disconnect() -> None:
        # Gateway dropped (discord.py reconnects by itself). Still healthy — the
        # loop is alive — but the label tells operators why nothing is happening.
        HEARTBEAT["state"] = "gateway_disconnected"
        log.warning("gateway connection dropped")

    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.CommandNotFound):
            await interaction.response.send_message(
                "This stale command was removed. Use Clawy's current command list.",
                ephemeral=True,
            )
            return
        log.exception("application command failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Command failed. Check bot logs.", ephemeral=True)
        else:
            # Already deferred (e.g. slash/context-menu _context deferred
            # before the crash) — without this followup the user sees nothing
            # but a stuck "thinking…" placeholder. Give them the error too.
            try:
                await interaction.followup.send(
                    "Command failed. Check bot logs.", ephemeral=True
                )
            except discord.DiscordException:
                pass

    @bot.event
    async def on_command_error(ctx: commands.Context, error: Exception) -> None:
        # Commands the user typed that don't exist — silently ignore.
        if isinstance(error, commands.CommandNotFound):
            return

        # Argument parsing errors (bad user input, missing arg, unresolvable
        # member/channel/etc.) happen BEFORE cog_before_invoke runs, so our
        # CleanCommandCog hasn't deleted the !command yet. Do it here, and
        # send a transient hint so the admin sees what went wrong.
        from cogs._common import CleanCommandCog, ack, delete_cmd

        is_clean_cog = isinstance(ctx.cog, CleanCommandCog)

        if isinstance(error, commands.UserInputError):
            if is_clean_cog:
                await delete_cmd(ctx)
                # Show a short hint — use the original exception's message
                # (usually: "Member 'X' not found", "Missing required argument",
                # "Converting to 'int' failed").
                await ack(ctx, f"⚠️ {type(error).__name__}: {error}")
            else:
                log.warning("parse error: %s", error)
            return

        # CheckFailure = non-admin hit a gated command. cog_check already
        # deleted the message via CleanCommandCog, so just stay silent.
        if isinstance(error, commands.CheckFailure):
            return

        # Anything else — log and, if it came from a clean cog, clean up.
        if is_clean_cog:
            await delete_cmd(ctx)
            await ack(ctx, f"⚠️ command failed: {type(error).__name__}")
        log.warning("command error: %s", error)

    return bot


async def _main() -> None:
    # Point the STORE at the path from config, then init it
    STORE.path = CFG.db_path
    await STORE.init()

    HEARTBEAT["state"] = "loading_cogs"
    beat_task = asyncio.create_task(health.beat_forever(HEARTBEAT))

    bot = build_bot()
    await bot.load_extension("cogs.moderation")
    await bot.load_extension("cogs.admin")
    await bot.load_extension("cogs.members")
    await bot.load_extension("cogs.move")
    await bot.load_extension("cogs.purge")
    await bot.load_extension("cogs.sleep")
    await bot.load_extension("cogs.roles")
    await bot.load_extension("cogs.slash")

    stop = asyncio.Event()

    def _handle_signal() -> None:
        log.info("signal received, shutting down")
        stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            pass

    try:
        async with bot:
            bot_task = asyncio.create_task(bot.start(CFG.discord_token))
            stop_task = asyncio.create_task(stop.wait())
            done, _ = await asyncio.wait(
                {bot_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if stop_task in done:
                await bot.close()
            for t in done:
                if t.exception():
                    raise t.exception()  # type: ignore[misc]
    finally:
        HEARTBEAT["state"] = "stopping"
        beat_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat_task
        await OLLAMA.close()
        await STORE.close()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
