from __future__ import annotations

from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.firebase_repository import resolve_member_skips, safe_int, status_from_missed_days, utc_ms
from services.logger import log
from services.presentation import TRC_BLUE, TRC_GOLD, TRC_GREEN, add_block, build_trc_card

if TYPE_CHECKING:
    from main import TRCBot


class AnalyticsCog(commands.Cog):
    """Track risk state and build squad statistics."""

    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot
        self.missed_days_watch_loop.change_interval(minutes=self.bot.app_config.missed_days_poll_minutes)
        self.missed_days_watch_loop.start()

    def cog_unload(self) -> None:
        """Stop background loops when the cog unloads."""
        self.missed_days_watch_loop.cancel()

    async def maybe_defer(self, ctx: commands.Context) -> None:
        """Acknowledge slash interactions before long-running work starts."""
        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.defer()

    def build_analysis_card(self, summary: dict[str, Any], chief_names: list[str]):
        """Build one readable embed for a squad analysis card."""
        squad_label = self.bot.role_resolver.get_squad_display_name(summary["squad"])
        voice_hours = summary["total_voice_time"] / 3600 if summary["total_voice_time"] else 0
        chief_text = ", ".join(chief_names) if chief_names else "не найден"

        description = (
            f"Отряд: **{squad_label}**\n"
            f"Вождь: **{chief_text}**\n"
            f"Участников: **{summary['member_count']}**\n"
            f"Сообщений: **{summary['total_messages']}**\n"
            f"Голос: **{voice_hours:.2f} ч**"
        )
        card = build_trc_card(
            self.bot,
            f"TRC Analytics | {squad_label}",
            description,
            color=TRC_BLUE,
            banner_key="analytics",
        )

        if summary["member_count"] == 0:
            add_block(card.embed, "Сейчас", "В этом отряде пока нет участников на сайте.")
        else:
            risk_lines = [
                f"• {member['username']} ({member['missed_days']} пропуска)"
                for member in summary["risk_members"]
            ]
            top_lines = [
                f"• {member['username']} - {member['messages_count']} сообщений"
                for member in summary["top_active"]
            ]
            add_block(card.embed, "Кто в зоне риска", "\n".join(risk_lines) if risk_lines else "Никого.")
            add_block(card.embed, "Топ активности", "\n".join(top_lines) if top_lines else "Пока нет данных.")

        return card

    async def warn_member_about_missed_days(self, member_id: int, missed_days: int) -> bool:
        """Send a DM warning when a member reaches the risk zone."""
        card = build_trc_card(
            self.bot,
            "TRC Warning",
            "У тебя уже 4 пропуска. Следующий пропуск может привести к исключению из клана.",
            color=TRC_GOLD,
            banner_key="risk",
        )
        add_block(card.embed, "Текущее значение", f"{missed_days} пропуска")
        add_block(card.embed, "Что сделать", "Постарайся не пропускать следующие сборы и события.")

        user = self.bot.get_user(member_id)
        if user is None:
            try:
                user = await self.bot.fetch_user(member_id)
            except Exception as error:
                log("ANALYTICS", f"Failed to fetch user {member_id} for risk warning: {error}")
                return False

        try:
            await user.send(embed=card.embed, files=card.files)
            log("ANALYTICS", f"Risk warning sent to user {member_id}; current skipped days={missed_days}.")
            return True
        except discord.Forbidden:
            log("ANALYTICS", f"Cannot DM user {member_id}; direct messages are closed.")
            return False
        except Exception as error:
            log("ANALYTICS", f"Failed to send risk warning to user {member_id}: {error}")
            return False

    async def scan_missed_days(self) -> dict[str, int]:
        """Scan active members, sync risk state, and warn when the threshold is reached."""
        members_data = await self.bot.repository.get_all_members()
        watch_state = await self.bot.repository.get_missed_days_watch_state()
        watch_updates: dict[str, dict[str, Any]] = {}
        summary = {
            "members_scanned": 0,
            "status_updates": 0,
            "skip_sync_updates": 0,
            "warnings_sent": 0,
        }

        for member_id, record in members_data.items():
            if not isinstance(record, dict):
                continue

            summary["members_scanned"] += 1
            current_missed_days = max(0, resolve_member_skips(record))
            desired_status = status_from_missed_days(current_missed_days)
            current_status = str(record.get("status", "")).strip().lower()

            if current_status != desired_status:
                log("ANALYTICS", f"Updating status for {member_id}: {current_status or 'empty'} -> {desired_status}.")
                await self.bot.repository.set_member_fields(
                    member_id,
                    {
                        "status": desired_status,
                        "skips": current_missed_days,
                        "missed_days": current_missed_days,
                    },
                )
                summary["status_updates"] += 1
            elif safe_int(record.get("missed_days")) != current_missed_days:
                await self.bot.repository.set_member_fields(
                    member_id,
                    {
                        "skips": current_missed_days,
                        "missed_days": current_missed_days,
                    },
                )
                summary["skip_sync_updates"] += 1

            current_watch_state = watch_state.get(str(member_id), {})
            previous_missed_days = safe_int(current_watch_state.get("last_missed_days"))
            warning_sent_for_risk_cycle = bool(current_watch_state.get("warning_sent_for_risk_cycle"))

            should_warn = current_missed_days >= 4 and (
                previous_missed_days < 4 or not warning_sent_for_risk_cycle
            )

            if should_warn:
                sent = await self.warn_member_about_missed_days(int(member_id), current_missed_days)
                if sent:
                    summary["warnings_sent"] += 1
                warning_sent_for_risk_cycle = True
            elif current_missed_days < 4:
                warning_sent_for_risk_cycle = False

            watch_updates[str(member_id)] = {
                "last_missed_days": current_missed_days,
                "warning_sent_for_risk_cycle": warning_sent_for_risk_cycle,
                "last_checked_at": utc_ms(),
            }

        await self.bot.repository.update_missed_days_watch_state(watch_updates)
        return summary

    async def build_squad_statistics(
        self,
        guild: discord.Guild,
        squad_name: str,
        guild_members: list[discord.Member] | None = None,
    ) -> dict[str, Any]:
        """Build aggregated statistics for one squad."""
        members_data = await self.bot.repository.get_all_members()
        squad_members: list[dict[str, Any]] = []
        member_lookup = {
            member.id: member
            for member in (guild_members if guild_members is not None else guild.members)
        }

        for member_id, record in members_data.items():
            if not isinstance(record, dict):
                continue

            try:
                numeric_member_id = int(member_id)
            except (TypeError, ValueError):
                continue

            member = member_lookup.get(numeric_member_id)
            if member is None or member.bot or not self.bot.role_resolver.is_clan_member(member):
                continue
            if str(record.get("squad") or "").strip().lower() != squad_name:
                continue

            username = str(record.get("username") or member.display_name)
            messages_count = safe_int(record.get("messages_count"))
            voice_time = safe_int(record.get("voice_time"))
            missed_days = max(0, resolve_member_skips(record))
            status = str(record.get("status") or status_from_missed_days(missed_days))

            squad_members.append(
                {
                    "discord_id": str(member.id),
                    "username": username,
                    "messages_count": messages_count,
                    "voice_time": voice_time,
                    "missed_days": missed_days,
                    "skips": missed_days,
                    "status": status,
                }
            )

        risk_members = [member for member in squad_members if member["missed_days"] >= 4]
        top_active = sorted(
            squad_members,
            key=lambda item: (item["messages_count"], item["voice_time"]),
            reverse=True,
        )[:3]

        return {
            "guild_id": str(guild.id),
            "guild_name": guild.name,
            "squad": squad_name,
            "member_count": len(squad_members),
            "total_messages": sum(member["messages_count"] for member in squad_members),
            "total_voice_time": sum(member["voice_time"] for member in squad_members),
            "risk_members": risk_members,
            "top_active": top_active,
            "members": squad_members,
            "generated_at": utc_ms(),
        }

    @tasks.loop(minutes=5)
    async def missed_days_watch_loop(self) -> None:
        """Re-check skipped days on a schedule."""
        try:
            await self.scan_missed_days()
        except Exception as error:
            log("ANALYTICS", f"missed_days_watch_loop failed: {error}")

    @missed_days_watch_loop.before_loop
    async def before_missed_days_watch_loop(self) -> None:
        """Wait until the Discord client is ready."""
        await self.bot.wait_until_ready()

    @commands.hybrid_command(
        name="risk_scan_now",
        description="Проверить пропуски и статусы прямо сейчас.",
        aliases=["risk", "scan"],
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def risk_scan_now(self, ctx: commands.Context) -> None:
        """Run the skipped-days scan manually."""
        if not isinstance(ctx.author, discord.Member) or not self.bot.has_management_access(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        result = await self.scan_missed_days()
        card = build_trc_card(
            self.bot,
            "Проверка пропусков завершена",
            "Я проверил пропуски и обновил данные там, где это было нужно.",
            color=TRC_GREEN,
            banner_key="risk",
        )
        add_block(card.embed, "Проверено участников", str(result["members_scanned"]))
        add_block(card.embed, "Обновлено статусов", str(result["status_updates"]))
        add_block(card.embed, "Исправлено записей по пропускам", str(result["skip_sync_updates"]))
        add_block(card.embed, "Отправлено предупреждений", str(result["warnings_sent"]))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="analysis",
        description="Показать статистику по отряду.",
        aliases=["analyze", "stats"],
    )
    @app_commands.describe(squad="Название отряда: Emperors, Liders, Destroyers, Shadows, Recruits")
    @app_commands.guild_only()
    @commands.guild_only()
    async def analysis(self, ctx: commands.Context, *, squad: str | None = None) -> None:
        """Show live squad statistics to an admin or to the owning Chief."""
        if not isinstance(ctx.author, discord.Member):
            await ctx.send("Эту команду можно использовать только на сервере.")
            return

        await self.maybe_defer(ctx)

        requested_squad = self.bot.role_resolver.normalize_squad_name(squad) if squad else None
        if squad and requested_squad is None:
            valid_squads = ", ".join(
                self.bot.role_resolver.get_squad_display_name(item) for item in self.bot.role_resolver.squad_names
            )
            card = build_trc_card(
                self.bot,
                "Не понял название отряда",
                f"Попробуй один из вариантов: {valid_squads}.",
                color=TRC_GOLD,
                banner_key="analytics",
            )
            await ctx.send(embed=card.embed, files=card.files)
            return

        is_admin = self.bot.has_management_access(ctx.author)
        chief_squads = self.bot.role_resolver.get_chief_squads(ctx.author)

        if is_admin:
            target_squads = [requested_squad] if requested_squad else list(self.bot.role_resolver.squad_names)
        else:
            if not chief_squads:
                card = build_trc_card(
                    self.bot,
                    "Нет доступа",
                    "Эта команда доступна администратору или вождю нужного отряда.",
                    color=TRC_GOLD,
                    banner_key="analytics",
                )
                await ctx.send(embed=card.embed, files=card.files)
                return
            if requested_squad and requested_squad not in chief_squads:
                card = build_trc_card(
                    self.bot,
                    "Нет доступа",
                    "Ты можешь смотреть только тот отряд, где у тебя есть роли Chief и самого отряда.",
                    color=TRC_GOLD,
                    banner_key="analytics",
                )
                await ctx.send(embed=card.embed, files=card.files)
                return
            target_squads = [requested_squad] if requested_squad else list(chief_squads)

        guild_members = await self.bot.collect_guild_members(
            ctx.guild,
            label="analysis_command",
            prefer_http=True,
        )

        for squad_name in target_squads:
            summary = await self.build_squad_statistics(ctx.guild, squad_name, guild_members=guild_members)
            chiefs = self.bot.role_resolver.find_chiefs_for_squad(ctx.guild, squad_name, members=guild_members)
            chief_names = [chief.display_name for chief in chiefs]
            card = self.build_analysis_card(summary, chief_names)
            await ctx.send(embed=card.embed, files=card.files)


async def setup(bot: TRCBot) -> None:
    """Register the cog."""
    await bot.add_cog(AnalyticsCog(bot))
