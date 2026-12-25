from pathlib import Path
import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cogs.admin import AdminCog
from cogs.slash import SlashCog


def _msg(author_name: str, content: str) -> MagicMock:
    m = MagicMock(spec=discord.Message)
    m.author = MagicMock()
    m.author.display_name = author_name
    m.author.bot = False
    m.content = content
    return m


def _ctx(interaction: MagicMock | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.channel.name = "lobby"
    ctx.interaction = interaction
    ctx.channel.typing.return_value.__aenter__ = AsyncMock()
    ctx.channel.typing.return_value.__aexit__ = AsyncMock(return_value=False)
    return ctx


def _history_like_discord(items, captured: dict | None = None):
    """A history() stub that validates arguments like real discord.py.

    discord.py's _around_strategy does `around_id = around.id if around
    else None` — so `around` must be a Message-like object, and passing the
    raw int id raises AttributeError: 'int' object has no attribute 'id'.
    This stub reproduces that contract so the regression cannot slip back in.
    """
    def _history(*, limit=100, before=None, after=None, around=None, **kw):
        if captured is not None:
            captured["around"] = around
        if around is not None:
            _ = around.id  # AttributeError for an int, exactly like discord.py
        return _async_iter(items)
    return _history


def test_jumpin_focus_uses_surrounding_context_but_marks_target() -> None:
    async def run() -> None:
        focus = _msg("TamashiiColle", "My cat girls hurt their tail doing something I can't say in the lobby channel!")
        focus.id = 200
        neighbour = _msg("pies", "Merry Christmas friends")
        neighbour.id = 199
        ctx = _ctx()
        # history(around=...) yields newest first; target must be marked.
        seen: dict = {}
        ctx.channel.history = MagicMock(side_effect=_history_like_discord([focus, neighbour], seen))
        cog = AdminCog(MagicMock())
        captured: dict = {}

        async def fake_generate(system, user, images=None):
            captured["user"] = user
            return "Ooh, a scandal!"

        with patch("cogs.admin.OLLAMA.health", AsyncMock(return_value=True)), \
             patch("cogs.admin.OLLAMA.generate_text", fake_generate), \
             patch("cogs.admin.send_with_extras", AsyncMock()) as send:
            await cog.jumpin_focus(ctx, focus)

        assert ">>> TARGET TamashiiColle:" in captured["user"]
        # Context is present, but only as context — no greeting theft.
        assert "pies: Merry Christmas friends" in captured["user"]
        assert "Do not mention, greet, wish" in captured["user"]
        assert "Address only TamashiiColle" in captured["user"] or "address only" in captured["user"].lower()
        send.assert_awaited_once()
        # around must be the focus Message object — not focus.id (an int).
        ctx.channel.history.assert_called_once_with(around=focus, limit=9)
        assert seen["around"] is focus


def test_jumpin_focus_around_int_regression() -> None:
    """Regression: history(around=<int>) crashes in real discord.py.

    The old code passed around=focus.id; discord.py reads around.id on the
    argument, so an int raised AttributeError and the context-menu command
    died silently after the ephemeral defer. This pins the contract.
    """
    async def run() -> None:
        focus = _msg("TamashiiColle", "Hello!")
        focus.id = 200
        ctx = _ctx()
        ctx.channel.history = MagicMock(side_effect=_history_like_discord([focus]))
        cog = AdminCog(MagicMock())
        with patch("cogs.admin.OLLAMA.health", AsyncMock(return_value=True)), \
             patch("cogs.admin.OLLAMA.generate_text", AsyncMock(return_value="Hi!")), \
             patch("cogs.admin.send_with_extras", AsyncMock()):
            await cog.jumpin_focus(ctx, focus)
        # If the code ever passes an int again, the stub raises AttributeError
        # and this test fails instead of the command dying in production.
        assert ctx.channel.history.call_args.kwargs["around"] is focus

    asyncio.run(run())

    asyncio.run(run())


async def _async_iter(items):
    for item in items:
        yield item


def test_jumpin_focus_clears_thinking_placeholder() -> None:
    async def run() -> None:
        focus = _msg("TamashiiColle", "Hello!")
        interaction = MagicMock()
        interaction.followup.send = AsyncMock()
        ctx = _ctx(interaction=interaction)
        cog = AdminCog(MagicMock())
        with patch("cogs.admin.OLLAMA.health", AsyncMock(return_value=True)), \
             patch("cogs.admin.OLLAMA.generate_text", AsyncMock(return_value="Hi!")), \
             patch("cogs.admin.send_with_extras", AsyncMock()):
            await cog.jumpin_focus(ctx, focus)
        interaction.followup.send.assert_awaited_once_with("Jumped in.", ephemeral=True)

    asyncio.run(run())


def test_context_menu_jump_in_uses_focus_not_history() -> None:
    async def run() -> None:
        message = _msg("TamashiiColle", "Hello!")
        message.channel.id = 42
        interaction = MagicMock()
        interaction.channel_id = 42
        cog = SlashCog(MagicMock())
        context = MagicMock()
        admin = MagicMock()
        admin.jumpin_focus = AsyncMock()
        cog.bot.get_cog.return_value = admin
        with patch.object(SlashCog, "_context", new=AsyncMock(return_value=context)):
            await cog.jump_in_here(interaction, message)
        admin.jumpin_focus.assert_awaited_once_with(context, message)

    asyncio.run(run())
