from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.firebase_repository import safe_int, utc_ms
from services.logger import log
from services.presentation import TRC_GREEN, TRC_GOLD, add_block, build_trc_card

if TYPE_CHECKING:
    from main import TRCBot


class ReportsCog(commands.Cog):
    """Build and deliver scheduled squad reports for Chiefs."""

    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot
        self.report_dispatch_loop.change_interval(minutes=self.bot.app_config.report_check_minutes)
        self.report_dispatch_loop.start()

    def cog_unload(self) -> None:
        """Stop background loops when the cog unloads."""
        self.report_dispatch_loop.cancel()

    async def maybe_defer(self, ctx: commands.Context) -> None:
        """Acknowledge slash interactions before long-running work starts."""
        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.defer()

    def build_report_card(self, summary: dict[str, Any]):
        """Build a readable DM report card for one squad chief."""
        squad_label = self.bot.role_resolver.get_squad_display_name(summary["squad"])
        voice_hours = summary["total_voice_time"] / 3600 if summary["total_voice_time"] else 0

        card = build_trc_card(
            self.bot,
            f"Chief Report | {squad_label}",
            "Сводка по отряду за текущий период.",
            color=TRC_GREEN,
            banner_key="reports",
        )
        add_block(card.embed, "Участников", str(summary["member_count"]))
        add_block(card.embed, "Сообщений", str(summary["total_messages"]))
        add_block(card.embed, "Голос", f"{voice_hours:.2f} ч")

        risk_lines = [
            f"• {member['username']} ({member['missed_days']} пропуска)"
            for member in summary["risk_members"]
        ]
        if not risk_lines:
            risk_lines.append("• Сейчас таких игроков нет.")

        top_lines = [
            f"• {member['username']} - {member['messages_count']} сообщений"
            for member in summary["top_active"]
        ]
        if not top_lines:
            top_lines.append("• Пока нет данных по активности.")

        add_block(card.embed, "Кто в зоне риска", "\n".join(risk_lines))
        add_block(card.embed, "Топ активности", "\n".join(top_lines))
        return card

    async def send_reports(self, trigger: str, guilds: list[discord.Guild] | None = None) -> dict[str, Any]:
        """Build and send reports to all matching chiefs."""
        analytics_cog = self.bot.get_cog("AnalyticsCog")
        if analytics_cog is None:
            log("REPORTS", "AnalyticsCog was not found. Report dispatch aborted.")
            return {
                "chief_messages_sent": 0,
                "squad_reports_built": 0,
                "empty_squads": [],
                "skipped_no_chief": [],
                "failed_deliveries": [],
                "chief_assignments": [],
            }

        summary_payload: dict[str, Any] = {
            "chief_messages_sent": 0,
            "squad_reports_built": 0,
            "empty_squads": [],
            "skipped_no_chief": [],
            "failed_deliveries": [],
            "chief_assignments": [],
        }

        target_guilds = guilds or list(self.bot.guilds)

        for guild in target_guilds:
            guild_members = await self.bot.collect_guild_members(
                guild,
                label="report_dispatch",
                prefer_http=True,
            )

            for squad_name in self.bot.role_resolver.squad_names:
                chiefs = self.bot.role_resolver.find_chiefs_for_squad(guild, squad_name, members=guild_members)
                squad_label = self.bot.role_resolver.get_squad_display_name(squad_name)
                chief_names = [chief.display_name for chief in chiefs]
                summary_payload["chief_assignments"].append(
                    f"{guild.name}: {squad_label} -> {', '.join(chief_names) if chief_names else 'нет вождя'}"
                )

                if not chiefs:
                    log("REPORTS", f"No Chief found for squad '{squad_name}' in guild '{guild.name}'. Report skipped.")
                    summary_payload["skipped_no_chief"].append(f"{guild.name}: {squad_label}")
                    continue

                summary = await analytics_cog.build_squad_statistics(guild, squad_name, guild_members=guild_members)
                summary_payload["squad_reports_built"] += 1
                if summary["member_count"] == 0:
                    summary_payload["empty_squads"].append(f"{guild.name}: {squad_label}")
                delivered_to: list[str] = []
                for chief in chiefs:
                    try:
                        report_card = self.build_report_card(summary)
                        await chief.send(embed=report_card.embed, files=report_card.files)
                        delivered_to.append(str(chief.id))
                        summary_payload["chief_messages_sent"] += 1
                        log("REPORTS", f"Report for squad '{squad_name}' delivered to Chief {chief.display_name}.")
                    except Exception as error:
                        summary_payload["failed_deliveries"].append(f"{guild.name}: {squad_label} -> {chief.display_name}")
                        log("REPORTS", f"Failed to deliver report to Chief {chief.display_name}: {error}")

                await self.bot.repository.save_report_snapshot(
                    guild.id,
                    squad_name,
                    {
                        **summary,
                        "trigger": trigger,
                        "delivered_to": delivered_to,
                        "saved_at": utc_ms(),
                    },
                )

        return summary_payload

    async def run_manual_reports_job(
        self,
        guild: discord.Guild,
        channel: discord.abc.Messageable,
        requester_name: str,
    ) -> None:
        """Run report dispatch in the background and post the final result to the channel."""
        try:
            result = await asyncio.wait_for(self.send_reports("manual", guilds=[guild]), timeout=90)
            await self.bot.repository.set_report_dispatch_state(
                {
                    "last_dispatch_at": utc_ms(),
                    "last_interval_hours": self.bot.app_config.report_interval_hours,
                }
            )

            card = build_trc_card(
                self.bot,
                "Отчёты готовы",
                f"{requester_name}, я закончил собирать и отправлять отчёты вождям.",
                color=TRC_GREEN if not result["failed_deliveries"] else TRC_GOLD,
                banner_key="reports",
            )
            add_block(card.embed, "Собрано отчётов", str(result["squad_reports_built"]))
            add_block(card.embed, "Отправлено ЛС", str(result["chief_messages_sent"]))
            add_block(card.embed, "Пустые отряды", ", ".join(result["empty_squads"]) if result["empty_squads"] else "нет")
            add_block(
                card.embed,
                "Отряды без вождя",
                ", ".join(result["skipped_no_chief"]) if result["skipped_no_chief"] else "нет",
            )
            add_block(
                card.embed,
                "Кому не дошло",
                ", ".join(result["failed_deliveries"]) if result["failed_deliveries"] else "нет",
            )
            add_block(
                card.embed,
                "Распознавание вождей",
                "\n".join(result["chief_assignments"]) if result["chief_assignments"] else "нет данных",
            )
            await channel.send(embed=card.embed, files=card.files)
        except asyncio.TimeoutError:
            log("REPORTS", "Manual report job timed out.")
            card = build_trc_card(
                self.bot,
                "Отчёты не успели завершиться",
                f"{requester_name}, задача выполнялась слишком долго и была остановлена.",
                color=TRC_GOLD,
                banner_key="risk",
            )
            await channel.send(embed=card.embed, files=card.files)
        except Exception as error:
            log("REPORTS", f"Manual report job failed: {error}")
            card = build_trc_card(
                self.bot,
                "Не удалось закончить отчёты",
                f"{requester_name}, во время отправки произошла ошибка: {error}",
                color=TRC_GOLD,
                banner_key="risk",
            )
            await channel.send(embed=card.embed, files=card.files)

    async def dispatch_reports_if_due(self) -> None:
        """Send the next scheduled report batch when the interval has elapsed."""
        state = await self.bot.repository.get_report_dispatch_state()
        last_dispatch_at = safe_int(state.get("last_dispatch_at"))
        interval_ms = self.bot.app_config.report_interval_hours * 60 * 60 * 1000
        now = utc_ms()

        if last_dispatch_at and now - last_dispatch_at < interval_ms:
            return

        log("REPORTS", "Starting scheduled Chief report dispatch.")
        await self.send_reports("scheduled")
        await self.bot.repository.set_report_dispatch_state(
            {
                "last_dispatch_at": now,
                "last_interval_hours": self.bot.app_config.report_interval_hours,
            }
        )

    @tasks.loop(minutes=15)
    async def report_dispatch_loop(self) -> None:
        """Check whether the next scheduled report batch is due."""
        try:
            await self.dispatch_reports_if_due()
        except Exception as error:
            log("REPORTS", f"report_dispatch_loop failed: {error}")

    @report_dispatch_loop.before_loop
    async def before_report_dispatch_loop(self) -> None:
        """Wait until the Discord client is ready."""
        await self.bot.wait_until_ready()

    @commands.hybrid_command(
        name="send_reports_now",
        description="Собрать и отправить отчёты вождям прямо сейчас.",
        aliases=["reports"],
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def send_reports_now(self, ctx: commands.Context) -> None:
        """Manually dispatch current reports to all Chiefs."""
        if not isinstance(ctx.author, discord.Member) or not self.bot.has_management_access(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождам клана.")
            return
        await self.maybe_defer(ctx)
        card = build_trc_card(
            self.bot,
            "Отчёты запущены",
            "Я начал собирать отчёты для вождей. Итоговое сообщение пришлю отдельно.",
            color=TRC_GREEN,
            banner_key="reports",
        )
        await ctx.send(embed=card.embed, files=card.files)
        if ctx.channel is None or ctx.guild is None:
            return
        self.bot.start_background_task(
            self.run_manual_reports_job(ctx.guild, ctx.channel, ctx.author.display_name),
            label=f"manual_reports_{ctx.author.id}",
        )


async def setup(bot: TRCBot) -> None:
    """Register the cog."""
    await bot.add_cog(ReportsCog(bot))
