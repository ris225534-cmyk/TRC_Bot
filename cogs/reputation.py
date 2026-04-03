from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from services.logger import log
from services.presentation import TRC_GOLD, TRC_GREEN, TRC_ORANGE, TrcCard, add_block, build_trc_card
from services.reputation import (
    RICE_COOLDOWN_SECONDS,
    build_rice_progress_bar,
    format_rice_cooldown,
    get_next_rice_level,
    resolve_rice_level,
    roll_rice_amount,
)

if TYPE_CHECKING:
    from main import TRCBot


class ReputationCog(commands.Cog):
    """Rice Respect System for lightweight clan reputation."""

    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot

    async def maybe_defer(self, ctx: commands.Context) -> None:
        """Acknowledge slash interactions before longer work."""
        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.defer()

    def can_join_rice_system(self, member: discord.Member) -> bool:
        """Return True when the member may give and receive rice respect."""
        return self.bot.role_resolver.is_clan_member(member) or self.bot.has_management_access(member)

    async def get_profile_payload(self, member: discord.Member) -> dict[str, Any]:
        """Return one reputation profile with sensible defaults."""
        profile = await self.bot.repository.get_reputation_profile(member.id)
        if isinstance(profile, dict):
            return profile
        return {
            "member_id": str(member.id),
            "display_name": member.display_name,
            "rep": 0,
            "given_total": 0,
            "received_total": 0,
        }

    def build_rep_card(self, member: discord.Member, profile: dict[str, Any]) -> TrcCard:
        """Build a polished rice profile card."""
        rep_value = int(profile.get("rep") or 0)
        given_total = int(profile.get("given_total") or 0)
        received_total = int(profile.get("received_total") or 0)
        current_level = resolve_rice_level(rep_value)
        next_level = get_next_rice_level(rep_value)

        card = build_trc_card(
            self.bot,
            "🍚 Rice Respect",
            f"Карточка уважения для {member.mention}",
            color=TRC_GOLD,
            banner_key="profile",
            footer_text="TRC community mood • rice respect system",
        )
        embed = card.embed
        add_block(embed, "Текущий уровень", f"**{current_level.title}** ({rep_value} REP)")
        add_block(embed, "Рисовая шкала", build_rice_progress_bar(rep_value))
        if next_level is not None:
            add_block(
                embed,
                "Следующая ступень",
                f"{next_level.title} на {next_level.threshold} REP",
            )
        else:
            add_block(embed, "Следующая ступень", "Достигнут максимум TRC")
        add_block(embed, "Статистика", f"Выдано: {given_total}\nПолучено: {received_total}")
        return card

    @commands.hybrid_command(
        name="rice",
        description="Передать участнику +1 уважение по системе Rice Respect.",
        aliases=["respect_rice", "rep_give"],
    )
    @app_commands.describe(member="Кому хочешь передать rice respect", reason="За что даешь уважение")
    @app_commands.guild_only()
    @commands.guild_only()
    async def rice(self, ctx: commands.Context, member: discord.Member, *, reason: str | None = None) -> None:
        """Give a small amount of rice respect to another member."""
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("Эту команду можно использовать только на сервере.")
            return

        if member.bot:
            await ctx.send("Ботам rice respect не выдается.")
            return

        if member.id == ctx.author.id:
            await ctx.send("Себе rice выдавать нельзя. Только другим участникам.")
            return

        if not self.can_join_rice_system(ctx.author):
            await ctx.send("Rice Respect доступен только участникам клана и штабу.")
            return

        if not self.can_join_rice_system(member):
            await ctx.send("Выдать rice можно только участнику клана или члену штаба.")
            return

        await self.maybe_defer(ctx)

        gift_state = await self.bot.repository.get_reputation_gift_state(ctx.author.id)
        last_given_at = int((gift_state or {}).get("last_given_at") or 0)
        now_seconds = int(time.time())
        if last_given_at:
            elapsed_seconds = max(0, now_seconds - (last_given_at // 1000))
            cooldown_left = RICE_COOLDOWN_SECONDS - elapsed_seconds
            if cooldown_left > 0:
                card = build_trc_card(
                    self.bot,
                    "🍚 Рис еще остывает",
                    f"{ctx.author.mention}, до следующей выдачи осталось {format_rice_cooldown(cooldown_left)}.",
                    color=TRC_ORANGE,
                    banner_key="profile",
                    footer_text="TRC community mood • rice respect cooldown",
                )
                add_block(
                    card.embed,
                    "Когда можно снова",
                    f"Через {format_rice_cooldown(cooldown_left)} ты сможешь снова порадовать кого-то rice respect.",
                )
                await ctx.send(embed=card.embed, files=card.files)
                return

        previous_profile = await self.get_profile_payload(member)
        previous_level = resolve_rice_level(int(previous_profile.get("rep") or 0))
        amount = roll_rice_amount()

        result = await self.bot.repository.grant_reputation(
            giver_id=ctx.author.id,
            giver_name=ctx.author.display_name,
            receiver_id=member.id,
            receiver_name=member.display_name,
            amount=amount,
            reason=reason,
        )
        receiver_profile = dict(result.get("receiver_profile") or {})
        rep_value = int(receiver_profile.get("rep") or 0)
        current_level = resolve_rice_level(rep_value)

        card = build_trc_card(
            self.bot,
            "🍚 RICE RESPECT",
            f"{ctx.author.mention} ➜ {member.mention}\n\n**+{amount} Репутация**",
            color=TRC_GOLD if amount == 1 else TRC_GREEN,
            banner_key="profile",
            footer_text="TRC community mood • rice respect system",
        )
        if reason and reason.strip():
            add_block(card.embed, "За что", reason.strip())
        if amount > 1:
            add_block(card.embed, "Редкий бонус", f"Сегодня выпал lucky rice: **+{amount} REP**")
        add_block(card.embed, "Текущий уровень", f"{current_level.title} ({rep_value} REP)")
        add_block(card.embed, "Рисовая шкала", build_rice_progress_bar(rep_value))
        await ctx.send(embed=card.embed, files=card.files)

        if previous_level.title != current_level.title:
            level_card = build_trc_card(
                self.bot,
                "🔥 УЛУЧШЕНИЕ",
                f"{member.mention}\n**{previous_level.title} ➜ {current_level.title}**",
                color=TRC_GREEN,
                banner_key="reports",
                footer_text="TRC community mood • level up",
            )
            add_block(level_card.embed, "Новый статус", f"Теперь у игрока **{rep_value} REP**")
            await ctx.send(embed=level_card.embed, files=level_card.files)

        log(
            "RICE",
            f"{ctx.author.display_name} gave {amount} rice respect to {member.display_name}. Reason={reason or 'none'}",
        )

    @commands.hybrid_command(
        name="rep",
        description="Показать карточку репутации участника.",
        aliases=["rice_profile", "reputation"],
    )
    @app_commands.describe(member="Чью rice-карточку показать")
    @app_commands.guild_only()
    @commands.guild_only()
    async def rep(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        """Show a rice respect profile card."""
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("Эту команду можно использовать только на сервере.")
            return

        target = member or ctx.author
        profile = await self.get_profile_payload(target)
        card = self.build_rep_card(target, profile)
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="rep_top",
        description="Показать топ участников по Rice Respect.",
        aliases=["top_rep", "rice_top"],
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def rep_top(self, ctx: commands.Context) -> None:
        """Show the guild reputation leaderboard."""
        if ctx.guild is None:
            await ctx.send("Эту команду можно использовать только на сервере.")
            return

        await self.maybe_defer(ctx)
        all_profiles = await self.bot.repository.get_all_reputation_profiles()
        if not all_profiles:
            await ctx.send("Пока что в Rice Respect еще нет ни одной записи.")
            return

        current_members = {member.id: member for member in ctx.guild.members if not member.bot}
        leaderboard: list[tuple[discord.Member, dict[str, Any]]] = []

        for raw_member_id, payload in all_profiles.items():
            if not isinstance(payload, dict):
                continue
            try:
                member_id = int(raw_member_id)
            except (TypeError, ValueError):
                continue
            member = current_members.get(member_id)
            if member is None or not self.can_join_rice_system(member):
                continue
            leaderboard.append((member, payload))

        leaderboard.sort(
            key=lambda item: (
                int(item[1].get("rep") or 0),
                int(item[1].get("received_total") or 0),
            ),
            reverse=True,
        )

        top_rows = leaderboard[:10]
        card = build_trc_card(
            self.bot,
            "🏆 Rice Respect Top",
            "Самые уважаемые игроки TRC прямо сейчас.",
            color=TRC_GOLD,
            banner_key="reports",
            footer_text="TRC community mood • rice leaderboard",
        )

        if not top_rows:
            add_block(card.embed, "Сейчас пусто", "Пока что в этом сервере нет участников с репутацией.")
            await ctx.send(embed=card.embed, files=card.files)
            return

        medals = ("🥇", "🥈", "🥉")
        lines: list[str] = []
        for index, (member, payload) in enumerate(top_rows, start=1):
            rep_value = int(payload.get("rep") or 0)
            level = resolve_rice_level(rep_value)
            prefix = medals[index - 1] if index <= len(medals) else f"`#{index}`"
            lines.append(f"{prefix} {member.display_name} — **{rep_value} REP** • {level.title}")

        add_block(card.embed, "Топ уважения", "\n".join(lines))
        leader_member, leader_payload = top_rows[0]
        add_block(
            card.embed,
            "Лидер дня",
            build_rice_progress_bar(int(leader_payload.get("rep") or 0)) + f"\nСейчас впереди {leader_member.mention}",
        )
        await ctx.send(embed=card.embed, files=card.files)


async def setup(bot: TRCBot) -> None:
    """Register the cog."""
    await bot.add_cog(ReputationCog(bot))
