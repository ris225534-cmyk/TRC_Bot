from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.firebase_repository import safe_int, utc_ms
from services.logger import log
from services.presentation import TRC_BLUE, TRC_GOLD, TRC_GREEN, TRC_RED, add_block, build_trc_card, build_trc_embed
from services.roles import normalize_role_name

if TYPE_CHECKING:
    from main import TRCBot


CONSOLE_PANEL_TAG = "TRC_WAR_CONSOLE_PANEL_V1"
OPEN_TICKET_STATUSES = {"OPEN", "ACTIVE", "DISCUSSION"}
CLOSED_TICKET_STATUSES = {"DECLINED", "CLOSED", "FINISHED_WIN", "FINISHED_LOSE"}


@dataclass(frozen=True)
class TicketTypeMeta:
    """Static visual and naming metadata for one ticket type."""

    key: str
    label: str
    emoji: str
    channel_prefix: str
    color: discord.Color


TICKET_TYPES: dict[str, TicketTypeMeta] = {
    "war": TicketTypeMeta(
        key="war",
        label="Declare War",
        emoji="⚔️",
        channel_prefix="war-trc-vs",
        color=TRC_RED,
    ),
    "alliance": TicketTypeMeta(
        key="alliance",
        label="Alliance",
        emoji="🤝",
        channel_prefix="alliance-trc",
        color=TRC_GREEN,
    ),
    "negotiation": TicketTypeMeta(
        key="negotiation",
        label="Negotiation",
        emoji="💬",
        channel_prefix="negotiation-trc",
        color=TRC_BLUE,
    ),
    "report": TicketTypeMeta(
        key="report",
        label="Report",
        emoji="🚨",
        channel_prefix="report-trc",
        color=TRC_GOLD,
    ),
}


def slugify_channel_text(raw_value: str, *, fallback: str = "clan") -> str:
    """Build a Discord channel-friendly slug from user text."""
    slug = re.sub(r"[^a-z0-9]+", "-", raw_value.casefold()).strip("-")
    slug = slug[:40]
    return slug or fallback


def status_label(raw_status: str) -> str:
    """Map internal ticket statuses to compact user-friendly labels."""
    mapping = {
        "OPEN": "OPEN",
        "ACTIVE": "ACTIVE",
        "DISCUSSION": "DISCUSSION",
        "DECLINED": "DECLINED",
        "CLOSED": "CLOSED",
        "FINISHED_WIN": "FINISHED • WIN",
        "FINISHED_LOSE": "FINISHED • LOSE",
    }
    return mapping.get(raw_status, raw_status)


def format_discord_date(timestamp_ms: Any) -> str:
    """Render a Firebase millisecond timestamp as a Discord date token."""
    numeric_value = safe_int(timestamp_ms)
    if numeric_value <= 0:
        return "unknown date"
    return f"<t:{numeric_value // 1000}:d>"


class TicketRequestModal(discord.ui.Modal):
    """Modal form for creating one ticket request."""

    def __init__(self, cog: "WarCog", ticket_type: str) -> None:
        self.cog = cog
        self.ticket_type = ticket_type
        ticket_meta = TICKET_TYPES[ticket_type]

        super().__init__(title=f"{ticket_meta.emoji} {ticket_meta.label}")

        self.clan_name = discord.ui.TextInput(
            label="Clan Name",
            max_length=80,
            placeholder="Name of clan",
            required=True,
        )
        self.reason = discord.ui.TextInput(
            label="Reason",
            max_length=300,
            style=discord.TextStyle.paragraph,
            placeholder="Short reason",
            required=True,
        )
        self.total_bounty = discord.ui.TextInput(
            label="Total Bounty",
            max_length=80,
            placeholder="Example: 240M or 240000000",
            required=True,
        )
        self.additional_info = discord.ui.TextInput(
            label="Additional Info",
            max_length=400,
            style=discord.TextStyle.paragraph,
            required=False,
            placeholder="Optional",
        )

        self.add_item(self.clan_name)
        self.add_item(self.reason)
        self.add_item(self.total_bounty)
        self.add_item(self.additional_info)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        """Create a ticket and the private channel after modal submission."""
        await self.cog.create_ticket_from_modal(
            interaction=interaction,
            ticket_type=self.ticket_type,
            clan_name=str(self.clan_name.value).strip(),
            reason=str(self.reason.value).strip(),
            total_bounty=str(self.total_bounty.value).strip(),
            additional_info=str(self.additional_info.value or "").strip(),
        )


class WarConsoleView(discord.ui.View):
    """Persistent button panel in #war-console."""

    def __init__(self, cog: "WarCog") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="⚔️ Declare War",
        style=discord.ButtonStyle.danger,
        custom_id="trc_war_console_declare_war",
    )
    async def declare_war(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        """Open the WAR modal."""
        await interaction.response.send_modal(TicketRequestModal(self.cog, "war"))

    @discord.ui.button(
        label="🤝 Alliance",
        style=discord.ButtonStyle.success,
        custom_id="trc_war_console_alliance",
    )
    async def alliance(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        """Open the ALLIANCE modal."""
        await interaction.response.send_modal(TicketRequestModal(self.cog, "alliance"))

    @discord.ui.button(
        label="💬 Negotiation",
        style=discord.ButtonStyle.primary,
        custom_id="trc_war_console_negotiation",
    )
    async def negotiation(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        """Open the NEGOTIATION modal."""
        await interaction.response.send_modal(TicketRequestModal(self.cog, "negotiation"))

    @discord.ui.button(
        label="🚨 Report",
        style=discord.ButtonStyle.secondary,
        custom_id="trc_war_console_report",
    )
    async def report(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        """Open the REPORT modal."""
        await interaction.response.send_modal(TicketRequestModal(self.cog, "report"))


class TicketActionsView(discord.ui.View):
    """Persistent action buttons inside each ticket channel."""

    def __init__(self, cog: "WarCog", ticket_id: str) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.ticket_id = ticket_id
        self._install_buttons()

    def _install_buttons(self) -> None:
        accept_button = discord.ui.Button(
            label="✅ Accept",
            style=discord.ButtonStyle.success,
            custom_id=f"trc_ticket_accept_{self.ticket_id}",
        )
        decline_button = discord.ui.Button(
            label="❌ Decline",
            style=discord.ButtonStyle.danger,
            custom_id=f"trc_ticket_decline_{self.ticket_id}",
        )
        discuss_button = discord.ui.Button(
            label="💬 Discuss",
            style=discord.ButtonStyle.primary,
            custom_id=f"trc_ticket_discuss_{self.ticket_id}",
        )

        async def _accept(interaction: discord.Interaction) -> None:
            await self.cog.handle_ticket_button_action(interaction, self.ticket_id, "accept")

        async def _decline(interaction: discord.Interaction) -> None:
            await self.cog.handle_ticket_button_action(interaction, self.ticket_id, "decline")

        async def _discuss(interaction: discord.Interaction) -> None:
            await self.cog.handle_ticket_button_action(interaction, self.ticket_id, "discuss")

        accept_button.callback = _accept
        decline_button.callback = _decline
        discuss_button.callback = _discuss

        self.add_item(accept_button)
        self.add_item(decline_button)
        self.add_item(discuss_button)


class WarCog(commands.Cog):
    """Interactive WAR / Diplomacy / Ticket management for TRC."""

    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot
        self._ready_bootstrap_done = False
        self._bootstrap_lock = asyncio.Lock()
        self._staff_role_names = {
            normalize_role_name(role_name)
            for role_name in self.bot.app_config.war_staff_role_names
        }
        self.bot.add_view(WarConsoleView(self))
        self.auto_close_loop.start()

    def cog_unload(self) -> None:
        """Stop background loops when the cog unloads."""
        self.auto_close_loop.cancel()

    async def maybe_defer(self, ctx: commands.Context) -> None:
        """Acknowledge slash interactions before long-running work starts."""
        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.defer()

    def build_console_embed(self) -> discord.Embed:
        """Return the pinned console card with all ticket actions."""
        embed = build_trc_embed(
            self.bot,
            "WAR Console",
            "Use one button below to open a private ticket.",
            color=TRC_RED,
        )
        add_block(embed, "⚔️ Declare War", "Open a WAR request ticket.")
        add_block(embed, "🤝 Alliance", "Request alliance with another clan.")
        add_block(embed, "💬 Negotiation", "Start diplomacy/negotiation channel.")
        add_block(embed, "🚨 Report", "Submit report ticket for staff review.")
        add_block(embed, "How to close", "Staff can run `/close` inside a ticket channel.")
        return embed

    def build_ticket_embed(self, ticket: dict[str, Any]) -> discord.Embed:
        """Build the canonical ticket card shown inside the private channel."""
        ticket_type = str(ticket.get("ticket_type", "report"))
        ticket_meta = TICKET_TYPES.get(ticket_type, TICKET_TYPES["report"])
        current_status = str(ticket.get("status", "OPEN"))
        created_at = format_discord_date(ticket.get("created_at"))
        requested_by = str(ticket.get("requested_by_name", "Unknown"))

        embed = build_trc_embed(
            self.bot,
            f"{ticket_meta.emoji} {ticket_meta.label.upper()} REQUEST",
            color=ticket_meta.color,
        )
        add_block(embed, "Clan", str(ticket.get("clan_name") or "Unknown"))
        add_block(embed, "From", requested_by)
        add_block(embed, "Reason", str(ticket.get("reason") or "No reason"))
        add_block(embed, "Total Bounty", str(ticket.get("total_bounty") or "Not specified"))
        add_block(
            embed,
            "Additional",
            str(ticket.get("additional_info") or "No additional details"),
        )
        add_block(embed, "Status", status_label(current_status))
        add_block(embed, "Created", created_at)
        return embed

    def build_clan_stats_card(self, stats: dict[str, Any], active_wars_count: int):
        """Build the /clan_stats card."""
        card = build_trc_card(
            self.bot,
            "Статистика клана",
            "Общая статистика войн и репутации TRC.",
            color=TRC_GOLD,
            banner_key="war",
        )
        add_block(card.embed, "Всего войн", str(safe_int(stats.get("total_wars"))))
        add_block(card.embed, "Победы", str(safe_int(stats.get("wins"))))
        add_block(card.embed, "Поражения", str(safe_int(stats.get("losses"))))
        add_block(card.embed, "Репутация", str(safe_int(stats.get("reputation"))))
        add_block(card.embed, "Активных войн сейчас", str(active_wars_count))
        return card

    def build_wars_card(self, active_wars: list[dict[str, Any]], finished_wars: list[dict[str, Any]]):
        """Build the /wars history card."""
        card = build_trc_card(
            self.bot,
            "История войн",
            "Активные и недавно завершённые войны TRC.",
            color=TRC_BLUE,
            banner_key="war",
        )

        if active_wars:
            active_lines = [
                (
                    f"• TRC vs **{ticket.get('clan_name', 'Unknown')}** "
                    f"— {status_label(str(ticket.get('status', 'OPEN')))} "
                    f"— {format_discord_date(ticket.get('created_at'))}"
                )
                for ticket in active_wars[:10]
            ]
            add_block(card.embed, "Активные войны", "\n".join(active_lines))
        else:
            add_block(card.embed, "Активные войны", "Сейчас активных войн нет.")

        if finished_wars:
            finished_lines = [
                (
                    f"• TRC vs **{ticket.get('clan_name', 'Unknown')}** "
                    f"— {status_label(str(ticket.get('status', 'CLOSED')))} "
                    f"— {format_discord_date(ticket.get('updated_at') or ticket.get('created_at'))}"
                )
                for ticket in finished_wars[:10]
            ]
            add_block(card.embed, "Завершённые", "\n".join(finished_lines))
        else:
            add_block(card.embed, "Завершённые", "Пока нет завершённых войн.")

        return card

    def build_close_card(self, ticket: dict[str, Any], final_status: str, result: str | None):
        """Build a compact summary after /close."""
        card = build_trc_card(
            self.bot,
            "Тикет закрыт",
            color=TRC_GREEN if final_status.startswith("FINISHED") else TRC_GOLD,
            banner_key="war",
        )
        add_block(card.embed, "Клан", str(ticket.get("clan_name") or "Unknown"))
        add_block(card.embed, "Тип", str(ticket.get("ticket_type") or "unknown"))
        add_block(card.embed, "Финальный статус", status_label(final_status))
        add_block(card.embed, "Результат", result or "нет")
        return card

    async def send_log(self, guild: discord.Guild, title: str, description: str, color: discord.Color) -> None:
        """Post one operation log to #war-logs."""
        logs_channel = await self.ensure_logs_channel(guild)
        if logs_channel is None:
            return

        embed = build_trc_embed(self.bot, title, description, color=color)
        try:
            await logs_channel.send(embed=embed)
        except Exception as error:
            log("WAR", f"Failed to send message to war logs channel in '{guild.name}': {error}")

    async def ensure_logs_channel(self, guild: discord.Guild) -> discord.TextChannel | None:
        """Find or create #war-logs."""
        target_name = self.bot.app_config.war_logs_channel_name
        for channel in guild.text_channels:
            if normalize_role_name(channel.name) == normalize_role_name(target_name):
                return channel

        try:
            created = await guild.create_text_channel(
                name=target_name,
                reason="TRC WAR system logs channel",
            )
            log("WAR", f"Created logs channel '{created.name}' in '{guild.name}'.")
            return created
        except Exception as error:
            log("WAR", f"Failed to create logs channel in '{guild.name}': {error}")
            return None

    async def ensure_console_channel(self, guild: discord.Guild) -> discord.TextChannel | None:
        """Find or create #war-console and ensure one pinned panel message."""
        target_name = self.bot.app_config.war_console_channel_name
        console_channel: discord.TextChannel | None = None

        for channel in guild.text_channels:
            if normalize_role_name(channel.name) == normalize_role_name(target_name):
                console_channel = channel
                break

        if console_channel is None:
            try:
                console_channel = await guild.create_text_channel(
                    name=target_name,
                    reason="TRC WAR system control panel",
                )
                log("WAR", f"Created console channel '{console_channel.name}' in '{guild.name}'.")
            except Exception as error:
                log("WAR", f"Failed to create war console channel in '{guild.name}': {error}")
                return None

        try:
            panel_message = await self.find_console_panel_message(console_channel)
            if panel_message is None:
                panel_view = WarConsoleView(self)
                panel_message = await console_channel.send(
                    content=CONSOLE_PANEL_TAG,
                    embed=self.build_console_embed(),
                    view=panel_view,
                )
                await panel_message.pin(reason="TRC WAR console panel")
                await self.safe_delete_system_pin_notice(console_channel)
                log("WAR", f"Created WAR panel in '{guild.name}' ({console_channel.name}).")
            else:
                panel_view = WarConsoleView(self)
                await panel_message.edit(
                    content=CONSOLE_PANEL_TAG,
                    embed=self.build_console_embed(),
                    view=panel_view,
                )
        except Exception as error:
            log("WAR", f"Failed to setup WAR panel in '{guild.name}': {error}")

        return console_channel

    async def find_console_panel_message(self, channel: discord.TextChannel) -> discord.Message | None:
        """Return the existing panel message in #war-console when it exists."""
        bot_user_id = self.bot.user.id if self.bot.user else None
        try:
            async for message in channel.history(limit=40):
                if bot_user_id is not None and message.author.id != bot_user_id:
                    continue
                if (message.content or "").strip() == CONSOLE_PANEL_TAG:
                    return message
        except Exception:
            return None
        return None

    async def safe_delete_system_pin_notice(self, channel: discord.TextChannel) -> None:
        """Delete the 'pinned a message' service notice when possible."""
        try:
            async for message in channel.history(limit=10):
                if message.type == discord.MessageType.pins_add:
                    await message.delete()
                    return
        except Exception:
            return

    def get_staff_roles(self, guild: discord.Guild) -> list[discord.Role]:
        """Resolve configured staff role names to guild role objects."""
        roles: list[discord.Role] = []
        for role in guild.roles:
            if normalize_role_name(role.name) in self._staff_role_names:
                roles.append(role)
        return roles

    def can_manage_ticket(self, member: discord.Member) -> bool:
        """Check if the caller can run ticket moderation actions."""
        if self.bot.has_management_access(member):
            return True
        for role in member.roles:
            if normalize_role_name(role.name) in self._staff_role_names:
                return True
        return False

    async def pick_category_for_ticket(self, guild: discord.Guild) -> discord.CategoryChannel | None:
        """Prefer placing tickets under the same category as #war-console."""
        console_channel = await self.ensure_console_channel(guild)
        if console_channel is None:
            return None
        return console_channel.category

    async def build_unique_channel_name(self, guild: discord.Guild, base_name: str) -> str:
        """Return a unique channel name with numeric suffix if needed."""
        existing_names = {channel.name for channel in guild.channels}
        candidate = base_name[:95]
        if candidate not in existing_names:
            return candidate

        index = 2
        while True:
            candidate = f"{base_name[:85]}-{index}"
            if candidate not in existing_names:
                return candidate
            index += 1

    async def create_ticket_channel(
        self,
        guild: discord.Guild,
        ticket_type: str,
        clan_name: str,
        requester: discord.Member,
    ) -> discord.TextChannel:
        """Create a private ticket channel with requester + staff access."""
        ticket_meta = TICKET_TYPES[ticket_type]
        clan_slug = slugify_channel_text(clan_name, fallback=f"clan-{requester.id}")
        base_name = f"{ticket_meta.channel_prefix}-{clan_slug}"
        unique_name = await self.build_unique_channel_name(guild, base_name)

        category = await self.pick_category_for_ticket(guild)
        support_roles = self.get_staff_roles(guild)

        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            requester: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True,
            ),
        }

        me = guild.me if guild.me is not None else guild.get_member(self.bot.user.id if self.bot.user else 0)
        if me is not None:
            overwrites[me] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True,
                manage_messages=True,
            )

        for role in support_roles:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True,
            )

        channel = await guild.create_text_channel(
            name=unique_name,
            category=category,
            overwrites=overwrites,
            reason=f"TRC {ticket_type} ticket from {requester.display_name}",
        )
        return channel

    async def create_ticket_from_modal(
        self,
        *,
        interaction: discord.Interaction,
        ticket_type: str,
        clan_name: str,
        reason: str,
        total_bounty: str,
        additional_info: str,
    ) -> None:
        """Create the ticket channel, send embed card, and persist ticket metadata."""
        if interaction.guild is None:
            await interaction.response.send_message("This action works only inside a server.", ephemeral=True)
            return

        requester = interaction.guild.get_member(interaction.user.id)
        if requester is None:
            await interaction.response.send_message("I could not identify your member profile in this guild.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            ticket_channel = await self.create_ticket_channel(
                guild=interaction.guild,
                ticket_type=ticket_type,
                clan_name=clan_name,
                requester=requester,
            )
        except Exception as error:
            await interaction.followup.send(
                f"I could not create the private ticket channel. Error: {error}",
                ephemeral=True,
            )
            return

        ticket_record = await self.bot.repository.create_war_ticket(
            {
                "ticket_type": ticket_type,
                "status": "OPEN",
                "guild_id": str(interaction.guild.id),
                "channel_id": str(ticket_channel.id),
                "clan_name": clan_name,
                "clan_slug": slugify_channel_text(clan_name, fallback=f"clan-{requester.id}"),
                "reason": reason,
                "total_bounty": total_bounty,
                "additional_info": additional_info,
                "requested_by_id": str(requester.id),
                "requested_by_name": requester.display_name,
            }
        )
        ticket_id = str(ticket_record.get("ticket_id"))
        ticket_view = TicketActionsView(self, ticket_id)
        self.bot.add_view(ticket_view)

        ticket_message = await ticket_channel.send(
            content=f"{requester.mention}, your request has been created.",
            embed=self.build_ticket_embed(ticket_record),
            view=ticket_view,
        )

        await self.bot.repository.update_war_ticket(
            ticket_id,
            {
                "ticket_message_id": str(ticket_message.id),
            },
        )
        await self.bot.repository.append_war_history(
            {
                "ticket_id": ticket_id,
                "ticket_type": ticket_type,
                "guild_id": str(interaction.guild.id),
                "channel_id": str(ticket_channel.id),
                "clan_name": clan_name,
                "status": "OPEN",
                "event": "CREATED",
                "actor_id": str(requester.id),
                "actor_name": requester.display_name,
            }
        )

        await self.send_log(
            interaction.guild,
            "Ticket created",
            f"{requester.display_name} created `{ticket_type}` ticket for clan **{clan_name}**.",
            color=TICKET_TYPES[ticket_type].color,
        )
        await interaction.followup.send(
            f"Done. Ticket created: {ticket_channel.mention}",
            ephemeral=True,
        )

    async def refresh_ticket_message(self, ticket: dict[str, Any]) -> None:
        """Edit the original ticket embed when state changes."""
        guild_id = safe_int(ticket.get("guild_id"))
        channel_id = safe_int(ticket.get("channel_id"))
        message_id = safe_int(ticket.get("ticket_message_id"))
        ticket_id = str(ticket.get("ticket_id"))

        if guild_id <= 0 or channel_id <= 0 or message_id <= 0 or not ticket_id:
            return

        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return

        try:
            message = await channel.fetch_message(message_id)
            view = TicketActionsView(self, ticket_id) if str(ticket.get("status")) in OPEN_TICKET_STATUSES else None
            if view is not None:
                self.bot.add_view(view, message_id=message_id)
            await message.edit(embed=self.build_ticket_embed(ticket), view=view)
        except Exception as error:
            log("WAR", f"Failed to refresh ticket message {message_id}: {error}")

    async def handle_ticket_button_action(
        self,
        interaction: discord.Interaction,
        ticket_id: str,
        action: str,
    ) -> None:
        """Process Accept / Decline / Discuss button actions."""
        if interaction.guild is None:
            await interaction.response.send_message("This button works only in a server ticket channel.", ephemeral=True)
            return

        member = interaction.guild.get_member(interaction.user.id)
        if member is None:
            await interaction.response.send_message("Member profile not found in this guild.", ephemeral=True)
            return

        if not self.can_manage_ticket(member):
            await interaction.response.send_message("Only staff roles can manage tickets.", ephemeral=True)
            return

        ticket = await self.bot.repository.get_war_ticket(ticket_id)
        if ticket is None:
            await interaction.response.send_message("Ticket was not found in database.", ephemeral=True)
            return

        current_status = str(ticket.get("status", "OPEN"))
        if current_status in CLOSED_TICKET_STATUSES:
            await interaction.response.send_message("This ticket is already closed.", ephemeral=True)
            return

        if action == "accept":
            new_status = "ACTIVE"
            message_text = "Accepted. Prepare for action."
        elif action == "decline":
            new_status = "DECLINED"
            message_text = "Declined. Ticket closed."
        elif action == "discuss":
            new_status = "DISCUSSION"
            message_text = "Discussion mode enabled."
        else:
            await interaction.response.send_message("Unknown ticket action.", ephemeral=True)
            return

        update_fields: dict[str, Any] = {
            "status": new_status,
            "moderated_by_id": str(member.id),
            "moderated_by_name": member.display_name,
        }
        if new_status in CLOSED_TICKET_STATUSES:
            update_fields["closed_at"] = utc_ms()

        updated_ticket = await self.bot.repository.update_war_ticket(ticket_id, update_fields)
        if updated_ticket is None:
            await interaction.response.send_message("Failed to update ticket state in database.", ephemeral=True)
            return

        if action == "discuss":
            channel = interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None
            if channel is not None:
                new_channel_name = await self.build_unique_channel_name(
                    interaction.guild,
                    f"diplomacy-trc-{slugify_channel_text(str(updated_ticket.get('clan_name') or 'clan'))}",
                )
                try:
                    await channel.edit(name=new_channel_name, reason="WAR button: discuss")
                except Exception as error:
                    log("WAR", f"Failed to rename channel {channel.id} to diplomacy mode: {error}")

        if action == "decline":
            channel = interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None
            if channel is not None:
                await self.lock_ticket_channel(channel, updated_ticket)

        await self.bot.repository.append_war_history(
            {
                "ticket_id": ticket_id,
                "ticket_type": str(updated_ticket.get("ticket_type") or "report"),
                "guild_id": str(updated_ticket.get("guild_id") or interaction.guild.id),
                "channel_id": str(updated_ticket.get("channel_id") or ""),
                "clan_name": str(updated_ticket.get("clan_name") or "Unknown"),
                "status": new_status,
                "event": action.upper(),
                "actor_id": str(member.id),
                "actor_name": member.display_name,
            }
        )

        await self.refresh_ticket_message(updated_ticket)
        await self.send_log(
            interaction.guild,
            "Ticket updated",
            (
                f"{member.display_name} set ticket `{ticket_id}` to **{status_label(new_status)}** "
                f"for clan **{updated_ticket.get('clan_name', 'Unknown')}**."
            ),
            color=TICKET_TYPES.get(str(updated_ticket.get("ticket_type")), TICKET_TYPES["report"]).color,
        )
        await interaction.response.send_message(message_text)

    async def lock_ticket_channel(self, channel: discord.TextChannel, ticket: dict[str, Any]) -> None:
        """Lock ticket channel after closing/decline."""
        guild = channel.guild
        requester_id = safe_int(ticket.get("requested_by_id"))
        requester = guild.get_member(requester_id) if requester_id else None
        if requester is not None:
            try:
                await channel.set_permissions(requester, send_messages=False)
            except Exception as error:
                log("WAR", f"Failed to lock ticket sender permissions in channel {channel.id}: {error}")

        if not channel.name.startswith("closed-"):
            closed_name = f"closed-{channel.name}"[:95]
            try:
                await channel.edit(name=closed_name, reason="Ticket closed")
            except Exception as error:
                log("WAR", f"Failed to rename ticket channel {channel.id} to closed state: {error}")

    async def find_ticket_by_channel(self, guild: discord.Guild, channel_id: int) -> dict[str, Any] | None:
        """Find a ticket record by guild + channel id."""
        tickets = await self.bot.repository.get_war_tickets()
        matched: list[dict[str, Any]] = []
        for payload in tickets.values():
            if not isinstance(payload, dict):
                continue
            if safe_int(payload.get("guild_id")) != guild.id:
                continue
            if safe_int(payload.get("channel_id")) != channel_id:
                continue
            matched.append(payload)

        if not matched:
            return None

        matched.sort(key=lambda item: safe_int(item.get("updated_at") or item.get("created_at")), reverse=True)
        return matched[0]

    async def finalize_ticket(
        self,
        *,
        ticket: dict[str, Any],
        closed_by_name: str,
        closed_by_id: str,
        result: str | None,
        reason: str,
        guild: discord.Guild | None,
    ) -> dict[str, Any] | None:
        """Close a ticket and optionally update reputation stats."""
        ticket_id = str(ticket.get("ticket_id") or "")
        if not ticket_id:
            return None

        ticket_type = str(ticket.get("ticket_type") or "report")
        result_value = (result or "").strip().lower() or None
        current_status = str(ticket.get("status") or "OPEN")

        final_status = "CLOSED"
        delta_total_wars = 0
        delta_wins = 0
        delta_losses = 0
        delta_reputation = 0

        if ticket_type == "war" and result_value == "win":
            final_status = "FINISHED_WIN"
            delta_total_wars = 1
            delta_wins = 1
            delta_reputation = 1
        elif ticket_type == "war" and result_value == "lose":
            final_status = "FINISHED_LOSE"
            delta_total_wars = 1
            delta_losses = 1
            delta_reputation = -1
        elif current_status == "DECLINED":
            final_status = "DECLINED"

        updated_ticket = await self.bot.repository.update_war_ticket(
            ticket_id,
            {
                "status": final_status,
                "close_reason": reason,
                "close_result": result_value,
                "closed_at": utc_ms(),
                "closed_by_name": closed_by_name,
                "closed_by_id": closed_by_id,
            },
        )
        if updated_ticket is None:
            return None

        if delta_total_wars or delta_wins or delta_losses or delta_reputation:
            await self.bot.repository.update_war_stats(
                delta_total_wars=delta_total_wars,
                delta_wins=delta_wins,
                delta_losses=delta_losses,
                delta_reputation=delta_reputation,
            )

        await self.bot.repository.append_war_history(
            {
                "ticket_id": ticket_id,
                "ticket_type": ticket_type,
                "guild_id": str(updated_ticket.get("guild_id") or ""),
                "channel_id": str(updated_ticket.get("channel_id") or ""),
                "clan_name": str(updated_ticket.get("clan_name") or "Unknown"),
                "status": final_status,
                "event": "CLOSED",
                "actor_id": closed_by_id,
                "actor_name": closed_by_name,
                "result": result_value,
                "reason": reason,
            }
        )

        channel = None
        if guild is not None:
            channel_id = safe_int(updated_ticket.get("channel_id"))
            candidate = guild.get_channel(channel_id)
            if isinstance(candidate, discord.TextChannel):
                channel = candidate

        if channel is not None:
            await self.lock_ticket_channel(channel, updated_ticket)

        await self.refresh_ticket_message(updated_ticket)
        if guild is not None:
            await self.send_log(
                guild,
                "Ticket closed",
                (
                    f"{closed_by_name} closed ticket `{ticket_id}` "
                    f"with status **{status_label(final_status)}**."
                ),
                color=TRC_GOLD,
            )

        return updated_ticket

    async def restore_ticket_views(self) -> None:
        """Re-register persistent action views for open tickets after restart."""
        tickets = await self.bot.repository.get_war_tickets()
        restored = 0

        for payload in tickets.values():
            if not isinstance(payload, dict):
                continue
            ticket_id = str(payload.get("ticket_id") or "")
            message_id = safe_int(payload.get("ticket_message_id"))
            status = str(payload.get("status") or "OPEN")

            if not ticket_id or message_id <= 0:
                continue
            if status not in OPEN_TICKET_STATUSES:
                continue

            try:
                self.bot.add_view(TicketActionsView(self, ticket_id), message_id=message_id)
                restored += 1
            except Exception as error:
                log("WAR", f"Failed to restore persistent view for ticket {ticket_id}: {error}")

        log("WAR", f"Restored {restored} ticket action views.")

    async def bootstrap_war_system(self) -> None:
        """Ensure console/log channels and restore open ticket views."""
        async with self._bootstrap_lock:
            for guild in self.bot.guilds:
                await self.ensure_console_channel(guild)
                await self.ensure_logs_channel(guild)
            await self.restore_ticket_views()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Bootstrap the console panel once after bot startup."""
        if self._ready_bootstrap_done:
            return
        self._ready_bootstrap_done = True
        await self.bootstrap_war_system()

    @tasks.loop(minutes=30)
    async def auto_close_loop(self) -> None:
        """Close stale open tickets after configured timeout."""
        max_age_hours = max(0, self.bot.app_config.war_auto_close_hours)
        if max_age_hours <= 0:
            return

        now_ms = utc_ms()
        max_age_ms = max_age_hours * 60 * 60 * 1000
        tickets = await self.bot.repository.get_war_tickets()

        for payload in tickets.values():
            if not isinstance(payload, dict):
                continue
            status = str(payload.get("status") or "OPEN")
            if status not in OPEN_TICKET_STATUSES:
                continue

            last_touch_ms = safe_int(payload.get("updated_at") or payload.get("created_at"))
            if last_touch_ms <= 0:
                continue
            if now_ms - last_touch_ms < max_age_ms:
                continue

            guild_id = safe_int(payload.get("guild_id"))
            guild = self.bot.get_guild(guild_id) if guild_id > 0 else None
            await self.finalize_ticket(
                ticket=payload,
                closed_by_name="TRC Bot",
                closed_by_id=str(self.bot.user.id if self.bot.user else "0"),
                result=None,
                reason="auto_timeout",
                guild=guild,
            )

    @auto_close_loop.before_loop
    async def before_auto_close_loop(self) -> None:
        """Wait until Discord connection is fully ready."""
        await self.bot.wait_until_ready()

    @commands.hybrid_command(
        name="war_console_setup",
        description="Create or refresh #war-console and #war-logs.",
        aliases=["warsetup"],
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def war_console_setup(self, ctx: commands.Context) -> None:
        """Manual setup command for war console channels/panel."""
        if ctx.guild is None:
            await ctx.send("Эту команду можно использовать только на сервере.")
            return
        if not isinstance(ctx.author, discord.Member) or not self.can_manage_ticket(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        await self.ensure_console_channel(ctx.guild)
        await self.ensure_logs_channel(ctx.guild)
        card = build_trc_card(
            self.bot,
            "WAR-консоль готова",
            "Я обновил каналы консоли и логов. Проверь `#war-console`.",
            color=TRC_RED,
            banner_key="war",
        )
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="wars",
        description="Show active and finished TRC wars.",
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def wars(self, ctx: commands.Context) -> None:
        """Display active and finished war tickets for this guild."""
        if ctx.guild is None:
            await ctx.send("Эту команду можно использовать только на сервере.")
            return
        await self.maybe_defer(ctx)

        all_tickets = await self.bot.repository.get_war_tickets()
        war_tickets: list[dict[str, Any]] = []
        for payload in all_tickets.values():
            if not isinstance(payload, dict):
                continue
            if safe_int(payload.get("guild_id")) != ctx.guild.id:
                continue
            if str(payload.get("ticket_type")) != "war":
                continue
            war_tickets.append(payload)

        war_tickets.sort(key=lambda item: safe_int(item.get("created_at")), reverse=True)
        active_wars = [item for item in war_tickets if str(item.get("status")) in OPEN_TICKET_STATUSES]
        finished_wars = [item for item in war_tickets if str(item.get("status")) in CLOSED_TICKET_STATUSES]
        card = self.build_wars_card(active_wars, finished_wars)
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="war_history",
        description="Show recent WAR history entries with IDs.",
        aliases=["warlog", "wars_history"],
    )
    @app_commands.describe(limit="How many latest rows to show")
    @app_commands.guild_only()
    @commands.guild_only()
    async def war_history(self, ctx: commands.Context, limit: int = 10) -> None:
        """Display recent WAR history rows so staff can delete the unwanted ones."""
        if not isinstance(ctx.author, discord.Member) or not self.can_manage_ticket(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        history_rows = await self.bot.repository.get_war_history()
        if ctx.guild is not None:
            history_rows = [row for row in history_rows if safe_int(row.get("guild_id")) == ctx.guild.id]
        history_rows = history_rows[: max(1, min(limit, 15))]
        card = build_trc_card(
            self.bot,
            "WAR history",
            "Последние записи истории. ID можно использовать для удаления.",
            color=TRC_BLUE,
            banner_key="war",
        )
        if not history_rows:
            add_block(card.embed, "Сейчас", "История пока пустая.")
        else:
            lines = []
            for row in history_rows:
                lines.append(
                    f"• `{row.get('history_id', 'unknown')}` — {row.get('event', 'UNKNOWN')} — "
                    f"{row.get('clan_name', 'Unknown')} — {status_label(str(row.get('status', 'OPEN')))}"
                )
            add_block(card.embed, "Последние записи", "\n".join(lines))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="delete_war_log",
        description="Delete one WAR history row by history ID.",
        aliases=["warlog_delete"],
    )
    @app_commands.describe(history_id="History row ID from /war_history")
    @app_commands.guild_only()
    @commands.guild_only()
    async def delete_war_log(self, ctx: commands.Context, history_id: str) -> None:
        """Delete a single history row from the audit log."""
        if not isinstance(ctx.author, discord.Member) or not self.can_manage_ticket(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        deleted = await self.bot.repository.delete_war_history_item(history_id.strip())
        if not deleted:
            await ctx.send("Не нашёл запись истории с таким ID.")
            return
        card = build_trc_card(
            self.bot,
            "WAR log удалён",
            f"Я удалил запись истории `{history_id.strip()}`.",
            color=TRC_GOLD,
            banner_key="war",
        )
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="delete_war_entry",
        description="Delete one closed WAR ticket and its history by ticket ID.",
        aliases=["war_delete", "war_cleanup"],
    )
    @app_commands.describe(ticket_id="Ticket ID from Firebase history/cards")
    @app_commands.guild_only()
    @commands.guild_only()
    async def delete_war_entry(self, ctx: commands.Context, ticket_id: str) -> None:
        """Delete a closed ticket from the war list and remove its timeline rows."""
        if not isinstance(ctx.author, discord.Member) or not self.can_manage_ticket(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        ticket = await self.bot.repository.get_war_ticket(ticket_id.strip())
        if not isinstance(ticket, dict):
            await ctx.send("Не нашёл WAR-запись с таким ticket ID.")
            return
        if str(ticket.get("status") or "OPEN") in OPEN_TICKET_STATUSES:
            await ctx.send("Сначала закрой тикет. Удалять можно только завершённые WAR-записи.")
            return
        deleted_ticket = await self.bot.repository.delete_war_ticket(ticket_id.strip())
        deleted_history = await self.bot.repository.delete_war_history_by_ticket(ticket_id.strip())
        if not deleted_ticket:
            await ctx.send("Не удалось удалить WAR-запись.")
            return
        card = build_trc_card(
            self.bot,
            "WAR entry удалён",
            f"Я удалил тикет `{ticket_id.strip()}` и связанные записи истории.",
            color=TRC_GOLD,
            banner_key="war",
        )
        add_block(card.embed, "Сколько строк истории удалено", str(deleted_history))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="clan_stats",
        description="Show total wars, wins/losses, and clan reputation.",
        aliases=["clanstats"],
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def clan_stats(self, ctx: commands.Context) -> None:
        """Display global reputation counters and active war count."""
        if ctx.guild is None:
            await ctx.send("Эту команду можно использовать только на сервере.")
            return
        await self.maybe_defer(ctx)

        stats = await self.bot.repository.get_war_stats()
        all_tickets = await self.bot.repository.get_war_tickets()
        active_wars_count = 0
        for payload in all_tickets.values():
            if not isinstance(payload, dict):
                continue
            if safe_int(payload.get("guild_id")) != ctx.guild.id:
                continue
            if str(payload.get("ticket_type")) != "war":
                continue
            if str(payload.get("status")) in OPEN_TICKET_STATUSES:
                active_wars_count += 1
        card = self.build_clan_stats_card(stats, active_wars_count)
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(
        name="close",
        description="Close the current ticket channel.",
    )
    @app_commands.describe(result="For war tickets: win / lose / cancel")
    @app_commands.choices(
        result=[
            app_commands.Choice(name="win (+1 reputation)", value="win"),
            app_commands.Choice(name="lose (-1 reputation)", value="lose"),
            app_commands.Choice(name="cancel (no reputation)", value="cancel"),
        ]
    )
    @app_commands.guild_only()
    @commands.guild_only()
    async def close(self, ctx: commands.Context, result: str | None = None) -> None:
        """Close the ticket tied to the current channel."""
        if ctx.guild is None or ctx.channel is None:
            await ctx.send("Эту команду можно использовать только в канале тикета.")
            return
        if not isinstance(ctx.author, discord.Member):
            await ctx.send("Эту команду может использовать только участник сервера.")
            return
        if not self.can_manage_ticket(ctx.author):
            await ctx.send("Закрывать тикеты могут только роли штаба.")
            return

        await self.maybe_defer(ctx)

        ticket = await self.find_ticket_by_channel(ctx.guild, ctx.channel.id)
        if ticket is None:
            await ctx.send("Я не нашёл тикет, который привязан к этому каналу.")
            return

        normalized_result = (result or "").strip().lower() or None
        if normalized_result not in {None, "win", "lose", "cancel"}:
            await ctx.send("Для результата используй `win`, `lose` или `cancel`.")
            return

        updated_ticket = await self.finalize_ticket(
            ticket=ticket,
            closed_by_name=ctx.author.display_name,
            closed_by_id=str(ctx.author.id),
            result=None if normalized_result == "cancel" else normalized_result,
            reason="manual_close",
            guild=ctx.guild,
        )
        if updated_ticket is None:
            await ctx.send("Не удалось закрыть этот тикет в базе данных.")
            return

        card = self.build_close_card(
            updated_ticket,
            str(updated_ticket.get("status") or "CLOSED"),
            normalized_result,
        )
        await ctx.send(embed=card.embed, files=card.files)


async def setup(bot: TRCBot) -> None:
    """Register the cog."""
    await bot.add_cog(WarCog(bot))
