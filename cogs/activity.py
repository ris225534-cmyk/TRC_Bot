from __future__ import annotations

import time
from typing import TYPE_CHECKING

import discord
from discord.ext import commands

from services.logger import log

if TYPE_CHECKING:
    from main import TRCBot


class ActivityCog(commands.Cog):
    """Collect message and voice analytics for active clan members."""

    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot
        self._voice_seed_completed = False

    async def start_voice_session(self, member: discord.Member, reason: str) -> None:
        """Start tracking time in voice for a current clan member."""
        if member.bot:
            return
        if not self.bot.role_resolver.is_clan_member(member):
            return
        if member.voice is None or member.voice.channel is None:
            return
        if member.id in self.bot.voice_sessions:
            return

        await self.bot.repository.ensure_member_active_record(member.id, member.display_name, None)
        self.bot.voice_sessions[member.id] = time.monotonic()
        log("VOICE", f"Voice session started for {member.display_name} (ID: {member.id}), reason={reason}.")

    async def finish_voice_session(self, member: discord.Member, reason: str) -> None:
        """Finish voice tracking and store voice_time safely."""
        started_at = self.bot.voice_sessions.pop(member.id, None)
        if started_at is None:
            return

        duration_seconds = max(0, int(time.monotonic() - started_at))
        if duration_seconds <= 0:
            return

        is_current_clan_member = self.bot.role_resolver.is_clan_member(member)
        log(
            "VOICE",
            f"Voice session finished for {member.display_name}: {duration_seconds} sec, reason={reason}.",
        )

        if is_current_clan_member:
            await self.bot.repository.touch_member_activity(
                member.id,
                member.display_name,
                None,
                voice_delta_seconds=duration_seconds,
            )
            return

        active_update = await self.bot.repository.touch_member_activity(
            member.id,
            member.display_name,
            None,
            voice_delta_seconds=duration_seconds,
            restore_from_archive=False,
            create_if_missing=False,
        )
        if active_update is None:
            await self.bot.repository.touch_archived_member_activity(
                member.id,
                member.display_name,
                None,
                voice_delta_seconds=duration_seconds,
            )

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Seed voice sessions for members already connected to voice at startup."""
        if self._voice_seed_completed:
            return

        self._voice_seed_completed = True
        for guild in self.bot.guilds:
            for member in guild.members:
                if member.bot:
                    continue
                if member.voice is None or member.voice.channel is None:
                    continue
                if not self.bot.role_resolver.is_clan_member(member):
                    continue
                await self.start_voice_session(member, "startup_voice_seed")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Count each message from active clan members."""
        if message.author.bot:
            return
        if message.guild is None:
            return
        if not isinstance(message.author, discord.Member):
            return
        if not self.bot.role_resolver.is_clan_member(message.author):
            return

        log("ACTIVITY", f"Message from clan member {message.author.display_name}: '{message.content[:80]}'")
        await self.bot.repository.touch_member_activity(
            message.author.id,
            message.author.display_name,
            None,
            messages_delta=1,
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Track join/leave/move events for voice channels."""
        if member.bot:
            return

        is_clan_member = self.bot.role_resolver.is_clan_member(member)
        was_in_voice = before.channel is not None
        is_in_voice = after.channel is not None

        if not is_clan_member:
            if member.id in self.bot.voice_sessions and not is_in_voice:
                await self.finish_voice_session(member, "left_voice_without_clan_role")
            return

        if not was_in_voice and is_in_voice:
            await self.start_voice_session(member, "voice_join")
            return

        if was_in_voice and not is_in_voice:
            await self.finish_voice_session(member, "voice_leave")
            return

        if was_in_voice and is_in_voice and before.channel != after.channel:
            log(
                "VOICE",
                f"{member.display_name} moved from '{before.channel}' to '{after.channel}'. Session continues.",
            )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        """Keep voice tracking correct when clan role changes during a voice session."""
        before_is_clan_member = self.bot.role_resolver.is_clan_member(before)
        after_is_clan_member = self.bot.role_resolver.is_clan_member(after)

        if not before_is_clan_member and after_is_clan_member:
            if after.voice is not None and after.voice.channel is not None:
                await self.start_voice_session(after, "clan_role_added_while_in_voice")
            return

        if before_is_clan_member and not after_is_clan_member:
            if before.voice is not None and before.voice.channel is not None:
                await self.finish_voice_session(after, "clan_role_removed_while_in_voice")


async def setup(bot: TRCBot) -> None:
    """Register the cog."""
    await bot.add_cog(ActivityCog(bot))
