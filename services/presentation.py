from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import discord


TRC_GOLD = discord.Color.from_rgb(214, 170, 49)
TRC_GREEN = discord.Color.from_rgb(57, 201, 116)
TRC_RED = discord.Color.from_rgb(232, 78, 78)
TRC_BLUE = discord.Color.from_rgb(75, 149, 255)
TRC_ORANGE = discord.Color.from_rgb(242, 140, 40)
TRC_STEEL = discord.Color.from_rgb(126, 146, 176)

BANNER_DIRECTORY = Path(__file__).resolve().parent.parent / "assets" / "banners"
BANNER_FILE_MAP = {
    "default": "trc_default.png",
    "profile": "trc_profile.png",
    "analytics": "trc_analytics.png",
    "reports": "trc_reports.png",
    "event": "trc_event.png",
    "risk": "trc_risk.png",
    "war": "trc_war.png",
}


@dataclass(slots=True)
class TrcCard:
    """One ready-to-send Discord embed plus optional attached files."""

    embed: discord.Embed
    files: list[discord.File] = field(default_factory=list)


def resolve_banner_path(banner_key: str | None) -> Path | None:
    """Resolve one named banner file from the local assets directory."""
    if not banner_key:
        return None

    file_name = BANNER_FILE_MAP.get(banner_key)
    if not file_name:
        return None

    path = BANNER_DIRECTORY / file_name
    if not path.exists():
        return None
    return path


def build_banner_files(banner_key: str | None) -> list[discord.File]:
    """Return fresh file objects for one banner attachment."""
    banner_path = resolve_banner_path(banner_key)
    if banner_path is None:
        return []
    return [discord.File(str(banner_path), filename=banner_path.name)]


def build_trc_embed(
    bot: discord.Client,
    title: str,
    description: str = "",
    *,
    color: discord.Color | None = None,
    banner_key: str | None = None,
    footer_text: str = "The Rice Clan | Blox Fruits command network",
) -> discord.Embed:
    """Build one branded TRC embed with consistent styling."""
    embed = discord.Embed(
        title=title,
        description=description,
        color=color or TRC_GOLD,
        timestamp=discord.utils.utcnow(),
    )

    if bot.user is not None:
        avatar_url = bot.user.display_avatar.url
        embed.set_author(name="TRC Bot", icon_url=avatar_url)
        embed.set_thumbnail(url=avatar_url)

    banner_path = resolve_banner_path(banner_key)
    if banner_path is not None:
        embed.set_image(url=f"attachment://{banner_path.name}")

    embed.set_footer(text=footer_text)
    return embed


def build_trc_card(
    bot: discord.Client,
    title: str,
    description: str = "",
    *,
    color: discord.Color | None = None,
    banner_key: str | None = None,
    footer_text: str = "The Rice Clan | Blox Fruits command network",
) -> TrcCard:
    """Build a send-ready card with embed and banner files."""
    embed = build_trc_embed(
        bot,
        title,
        description,
        color=color,
        banner_key=banner_key,
        footer_text=footer_text,
    )
    return TrcCard(embed=embed, files=build_banner_files(banner_key))


def add_block(embed: discord.Embed, name: str, value: str) -> discord.Embed:
    """Append one non-inline field and return the embed for chaining."""
    embed.add_field(name=name, value=value, inline=False)
    return embed
