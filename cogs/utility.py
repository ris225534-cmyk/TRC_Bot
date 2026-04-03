from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from services.logger import log
from services.presentation import TRC_BLUE, TRC_GOLD, TRC_GREEN, TRC_RED, TrcCard, add_block, build_trc_card

if TYPE_CHECKING:
    from main import TRCBot


DEFAULT_EVENT_TEXT = (
    "Ивент уже начался.\n"
    "Пожалуйста, зайди на сервер и в голосовой канал как можно скорее."
)


class UtilityCog(commands.Cog):
    """User-facing utility commands such as help and event broadcast."""

    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot

    async def maybe_defer(self, ctx: commands.Context) -> None:
        """Acknowledge slash interactions before long-running work starts."""
        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.defer()

    def build_help_embed(self) -> TrcCard:
        """Return a branded command card for TRC staff."""
        card = build_trc_card(
            self.bot,
            "TRC Bot | Центр команд",
            "Все основные команды бота в одном месте.",
            color=TRC_BLUE,
            banner_key="default",
        )
        embed = card.embed
        add_block(
            embed,
            "Аналитика",
            (
                "`/analysis [squad]` - показать активность отряда.\n"
                "`/risk_scan_now` - проверить пропуски и зону риска."
            ),
        )
        add_block(
            embed,
            "Участники",
            (
                "`/sync_members_now` - пересканировать участников и сверить базу.\n"
                "`/retry_missing_profiles [member]` - заново отправить анкету тем, у кого не хватает данных.\n"
                "`/remind_profiles_now [member]` - вручную напомнить снова, не дожидаясь 3 часов.\n"
                "`/resume_profile` - самому перезапустить свою анкету."
            ),
        )
        add_block(
            embed,
            "Профиль",
            (
                "`/profile_change` - отправить заявку на смену Roblox ника или Bounty.\n"
                "`/profile_change_requests` - список заявок для штаба.\n"
                "`/approve_profile_change <id>` - подтвердить заявку.\n"
                "`/deny_profile_change <id>` - отклонить заявку."
            ),
        )
        add_block(
            embed,
            "Rice Respect",
            (
                "`/rice @user [reason]` - передать участнику rice respect.\n"
                "`/rep [member]` - показать уровень, REP и рисовую шкалу.\n"
                "`/rep_top` - показать топ участников по Rice Respect."
            ),
        )
        add_block(
            embed,
            "Отчеты и сбор",
            (
                "`/send_reports_now` - собрать и отправить отчеты вождям.\n"
                "`/event [text]` - разослать ЛС всем участникам клана."
            ),
        )
        add_block(
            embed,
            "WAR и тикеты",
            (
                "`/war_console_setup` - настроить `#war-console` и `#war-logs`.\n"
                "`/wars` - показать активные и завершенные войны.\n"
                "`/war_history` - показать последние WAR-логи с ID.\n"
                "`/delete_war_log <history_id>` - удалить одну строку WAR-истории.\n"
                "`/delete_war_entry <ticket_id>` - удалить завершенную WAR-запись и ее историю.\n"
                "`/clan_stats` - общая статистика войн и репутации.\n"
                "`/close [win|lose|cancel]` - закрыть текущий тикет."
            ),
        )
        add_block(
            embed,
            "Как бот понимает Chief",
            "Вождь определяется только по двум ролям: `Chief` и роль конкретного отряда.",
        )
        return card

    @app_commands.command(name="help", description="Показать список команд TRC Bot.")
    async def help_slash(self, interaction: discord.Interaction) -> None:
        """Show the branded help embed as a slash command."""
        card = self.build_help_embed()
        await interaction.response.send_message(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="event",
        description="Разослать сообщение о начале ивента всем участникам клана.",
        aliases=["announce"],
    )
    @app_commands.describe(message="Свой текст для ЛС. Если пусто, бот отправит стандартный.")
    @app_commands.guild_only()
    @commands.guild_only()
    async def event(self, ctx: commands.Context, *, message: str | None = None) -> None:
        """Send a DM broadcast to all current clan members."""
        if ctx.guild is None:
            await ctx.send("Эту команду можно использовать только на сервере.")
            return
        if not isinstance(ctx.author, discord.Member) or not self.bot.has_management_access(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return

        await self.maybe_defer(ctx)
        await ctx.send("Запускаю рассылку. Итог пришлю отдельным сообщением.")
        if ctx.channel is None:
            return
        self.bot.start_background_task(
            self.run_event_broadcast(
                guild=ctx.guild,
                channel=ctx.channel,
                requester_name=ctx.author.display_name,
                message=message,
            ),
            label=f"event_broadcast_{ctx.author.id}",
        )

    async def run_event_broadcast(
        self,
        *,
        guild: discord.Guild,
        channel: discord.abc.Messageable,
        requester_name: str,
        message: str | None,
    ) -> None:
        """Send clan-wide event DMs in the background and post the result to the channel."""
        try:
            payload_text = DEFAULT_EVENT_TEXT if not message or not message.strip() else message.strip()
            await self.bot.ensure_guild_chunk(guild, label="event_broadcast")

            recipients = [
                member
                for member in guild.members
                if not member.bot and self.bot.role_resolver.is_clan_member(member)
            ]

            sent_count = 0
            failed_members: list[str] = []

            for member in recipients:
                try:
                    dm_card = build_trc_card(
                        self.bot,
                        "Сбор на ивент",
                        payload_text,
                        color=TRC_GOLD,
                        banner_key="event",
                    )
                    await member.send(embed=dm_card.embed, files=dm_card.files)
                    sent_count += 1
                except Exception as error:
                    failed_members.append(member.display_name)
                    log("UTILITY", f"Failed to deliver event DM to {member.display_name}: {error}")
                await asyncio.sleep(0.05)

            result_card = build_trc_card(
                self.bot,
                "Рассылка завершена",
                f"{requester_name}, я закончил отправлять сообщения участникам клана.",
                color=TRC_GREEN if not failed_members else TRC_GOLD,
                banner_key="event",
            )
            add_block(result_card.embed, "Участников найдено", str(len(recipients)))
            add_block(result_card.embed, "ЛС отправлено", str(sent_count))
            add_block(
                result_card.embed,
                "Кому не дошло",
                ", ".join(failed_members) if failed_members else "Всем дошло",
            )
            await channel.send(embed=result_card.embed, files=result_card.files)
        except Exception as error:
            log("UTILITY", f"Event broadcast job failed: {error}")
            card = build_trc_card(
                self.bot,
                "Рассылка завершилась с ошибкой",
                f"{requester_name}, во время рассылки произошла ошибка: {error}",
                color=TRC_RED,
                banner_key="risk",
            )
            await channel.send(embed=card.embed, files=card.files)

    @event.error
    async def event_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        """Return a clear error for malformed event usage."""
        if isinstance(error, commands.BadArgument):
            card = build_trc_card(
                self.bot,
                "Не удалось запустить рассылку",
                "Похоже, текст команды указан неверно. Попробуй еще раз.",
                color=TRC_RED,
                banner_key="risk",
            )
            await ctx.send(embed=card.embed, files=card.files)
            return
        raise error


async def setup(bot: TRCBot) -> None:
    """Register the cog."""
    await bot.add_cog(UtilityCog(bot))
