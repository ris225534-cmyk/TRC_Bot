from __future__ import annotations

from discord.ext import commands

from services.presentation import TRC_BLUE, build_trc_card


class TRCHelpCommand(commands.HelpCommand):
    """Custom branded help output for prefix commands."""

    def get_command_signature(self, command: commands.Command) -> str:
        """Return a compact command usage string."""
        prefix = self.context.clean_prefix
        signature = command.signature.strip()
        return f"{prefix}{command.qualified_name} {signature}".strip()

    async def send_bot_help(self, mapping: dict[commands.Cog | None, list[commands.Command]]) -> None:
        """Render the main command center card."""
        bot = self.context.bot
        prefix = self.context.clean_prefix
        card = build_trc_card(
            bot,
            "TRC Bot | Помощь",
            "Все основные команды простым языком.",
            color=TRC_BLUE,
            banner_key="default",
        )
        embed = card.embed
        embed.add_field(
            name="Аналитика",
            value=(
                f"`{prefix}analysis [squad]` - показать статистику отряда.\n"
                f"`{prefix}risk_scan_now` - проверить пропуски и предупреждения."
            ),
            inline=False,
        )
        embed.add_field(
            name="Участники",
            value=(
                f"`{prefix}sync_members_now` - пересканировать участников и сверить Firebase.\n"
                f"`{prefix}retry_missing_profiles [member]` - заново отправить анкету.\n"
                f"`{prefix}remind_profiles_now [member]` - вручную напомнить снова, не дожидаясь 3 часов.\n"
                f"`{prefix}resume_profile` - перезапустить свою анкету."
            ),
            inline=False,
        )
        embed.add_field(
            name="Профиль",
            value=(
                f"`{prefix}profile_change` - отправить заявку на изменение данных.\n"
                f"`{prefix}profile_change_requests` - список заявок для штаба.\n"
                f"`{prefix}approve_profile_change <id>` - подтвердить заявку.\n"
                f"`{prefix}deny_profile_change <id>` - отклонить заявку."
            ),
            inline=False,
        )
        embed.add_field(
            name="Rice Respect",
            value=(
                f"`{prefix}rice @user [reason]` - передать участнику rice respect.\n"
                f"`{prefix}rep [member]` - показать rice-карточку игрока.\n"
                f"`{prefix}rep_top` - показать лидеров по REP."
            ),
            inline=False,
        )
        embed.add_field(
            name="Отчеты и сбор",
            value=(
                f"`{prefix}send_reports_now` - отправить отчеты вождям.\n"
                f"`{prefix}event [text]` - отправить ЛС всем участникам клана."
            ),
            inline=False,
        )
        embed.add_field(
            name="WAR и тикеты",
            value=(
                f"`{prefix}war_console_setup` - настроить #war-console и #war-logs.\n"
                f"`{prefix}wars` - показать активные и завершенные войны.\n"
                f"`{prefix}war_history` - показать последние WAR-логи с ID.\n"
                f"`{prefix}delete_war_log <history_id>` - удалить одну строку WAR-истории.\n"
                f"`{prefix}delete_war_entry <ticket_id>` - удалить завершенную WAR-запись.\n"
                f"`{prefix}clan_stats` - статистика войн и репутации.\n"
                f"`{prefix}close [win|lose|cancel]` - закрыть текущий тикет."
            ),
            inline=False,
        )
        embed.add_field(
            name="Подсказка",
            value=f"`{prefix}help команда` - подробности по одной команде.",
            inline=False,
        )
        await self.get_destination().send(embed=embed, files=card.files)

    async def send_command_help(self, command: commands.Command) -> None:
        """Render detailed help for one command."""
        bot = self.context.bot
        card = build_trc_card(
            bot,
            f"Команда: {command.qualified_name}",
            color=TRC_BLUE,
            banner_key="default",
        )
        embed = card.embed
        embed.add_field(name="Как использовать", value=f"`{self.get_command_signature(command)}`", inline=False)
        help_text = command.help or command.description or "Описание для этой команды пока не заполнено."
        embed.add_field(name="Что делает", value=help_text, inline=False)
        aliases = ", ".join(command.aliases) if command.aliases else "нет"
        embed.add_field(name="Другие названия", value=aliases, inline=False)
        await self.get_destination().send(embed=embed, files=card.files)

    async def send_error_message(self, error: str) -> None:
        """Show help-related errors in the same visual style."""
        bot = self.context.bot
        card = build_trc_card(bot, "Помощь", error, color=TRC_BLUE, banner_key="default")
        await self.get_destination().send(embed=card.embed, files=card.files)
