from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from services.configuration import AppConfig, decode_application_id_from_token, load_config
from services.firebase_repository import FirebaseRepository
from services.help_command import TRCHelpCommand
from services.logger import log
from services.roles import RoleResolver
from services.runtime_lock import SingleInstanceLock


COGS = (
    "cogs.members",
    "cogs.activity",
    "cogs.analytics",
    "cogs.reputation",
    "cogs.reports",
    "cogs.war",
    "cogs.utility",
)

EXIT_OK = 0
EXIT_CONFIG_ERROR = 2
EXIT_LOCK_ERROR = 3
EXIT_DISCORD_SETUP_ERROR = 4
EXIT_RUNTIME_ERROR = 10


class TRCBot(commands.Bot):
    """Main Discord bot class with shared services attached."""

    def __init__(self, app_config: AppConfig, repository: FirebaseRepository, role_resolver: RoleResolver) -> None:
        intents = discord.Intents.all()
        super().__init__(
            command_prefix=app_config.prefix,
            intents=intents,
            case_insensitive=True,
            strip_after_prefix=True,
            allowed_mentions=discord.AllowedMentions.none(),
            help_command=None,
        )
        self.app_config = app_config
        self.repository = repository
        self.role_resolver = role_resolver
        self.voice_sessions: dict[int, float] = {}
        self.background_tasks: set[asyncio.Task[None]] = set()
        self._app_command_sync_completed = False
        self.help_command = TRCHelpCommand()

    def has_management_access(self, member: discord.Member) -> bool:
        """Return True when the member may manage clan tools."""
        return self.role_resolver.has_management_access(member)

    def start_background_task(self, coro: Awaitable[None], *, label: str) -> asyncio.Task[None]:
        """Run a long bot job in the background and keep track of failures."""
        task = asyncio.create_task(coro, name=label)
        self.background_tasks.add(task)

        def _cleanup(finished_task: asyncio.Task[None]) -> None:
            self.background_tasks.discard(finished_task)
            try:
                finished_task.result()
            except Exception as error:
                log("TASK", f"Background task '{label}' failed: {error}")

        task.add_done_callback(_cleanup)
        return task

    async def ensure_guild_chunk(
        self,
        guild: discord.Guild,
        *,
        label: str,
        timeout_seconds: float = 15.0,
    ) -> bool:
        """Try to chunk a guild cache without letting commands hang forever."""
        if guild.chunked:
            return True

        try:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=timeout_seconds)
            return True
        except Exception as error:
            log("DISCORD", f"Guild chunk skipped for '{guild.name}' during {label}: {error}")
            return False

    async def collect_guild_members(
        self,
        guild: discord.Guild,
        *,
        label: str,
        timeout_seconds: float = 30.0,
        prefer_http: bool = False,
    ) -> list[discord.Member]:
        """Collect guild members with a cache-first approach and HTTP fallback."""
        chunk_ok = await self.ensure_guild_chunk(guild, label=label, timeout_seconds=timeout_seconds / 2)
        if chunk_ok and guild.members:
            cached_members = list(guild.members)
            expected_count = guild.member_count or 0
            cache_looks_complete = expected_count <= 0 or len(cached_members) >= max(1, expected_count - 1)
            if not prefer_http or cache_looks_complete:
                return cached_members

        async def _fetch_all() -> list[discord.Member]:
            fetched_members: list[discord.Member] = []
            async for member in guild.fetch_members(limit=None):
                fetched_members.append(member)
            return fetched_members

        try:
            fetched_members = await asyncio.wait_for(_fetch_all(), timeout=timeout_seconds)
            log("DISCORD", f"Fetched {len(fetched_members)} members for '{guild.name}' during {label}.")
            return fetched_members
        except Exception as error:
            log("DISCORD", f"Failed to fetch full member list for '{guild.name}' during {label}: {error}")
            return list(guild.members)

    async def setup_hook(self) -> None:
        """Load all cogs before the first on_ready."""
        for extension_name in COGS:
            await self.load_extension(extension_name)
            log("BOOT", f"Loaded extension: {extension_name}")

    async def sync_application_commands(self) -> None:
        """Register prefix-backed hybrid commands as slash commands."""
        if self._app_command_sync_completed:
            return

        synced_total = 0

        try:
            global_commands = await self.tree.sync()
            synced_total += len(global_commands)
            log("BOOT", f"Synced {len(global_commands)} global application commands.")
        except Exception as error:
            log("BOOT", f"Failed to sync global application commands: {error}")

        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                guild_commands = await self.tree.sync(guild=guild)
                synced_total += len(guild_commands)
                log(
                    "BOOT",
                    f"Synced {len(guild_commands)} guild application commands to '{guild.name}' (ID: {guild.id}).",
                )
            except Exception as error:
                log(
                    "BOOT",
                    f"Failed to sync application commands to guild '{guild.name}' (ID: {guild.id}): {error}",
                )

        self._app_command_sync_completed = True
        log("BOOT", f"Application command sync completed. Total commands synced: {synced_total}.")

    async def on_ready(self) -> None:
        """Log startup diagnostics and apply a polished TRC presence."""
        if self.user is None:
            return

        await self.sync_application_commands()
        await self.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="TRC wars, bounty and command center",
            ),
        )

        log("READY", f"Bot is online as {self.user} (ID: {self.user.id}).")
        log(
            "READY",
            "Active intents: "
            f"members={self.intents.members}, "
            f"presences={self.intents.presences}, "
            f"message_content={self.intents.message_content}.",
        )
        log("READY", f"Clan roles: {', '.join(self.app_config.clan_member_role_names)}")
        log("READY", f"Chief role: {self.app_config.chief_role_name}")
        log("READY", f"Squads: {', '.join(self.role_resolver.squad_names)}")

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        """Send readable replies for common prefix-command errors."""
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("Для этой команды нужны права администратора.")
            return

        if isinstance(error, commands.NoPrivateMessage):
            await ctx.send("Эту команду можно использовать только на сервере.")
            return

        if isinstance(error, commands.CommandOnCooldown):
            await ctx.send(f"Команда временно на паузе. Повтори через {error.retry_after:.1f} сек.")
            return

        if isinstance(error, commands.CheckFailure):
            await ctx.send("У тебя нет доступа к этой команде.")
            return

        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.send("Не хватает аргументов для команды. Посмотри `/help`.")
            return

        if isinstance(error, commands.MemberNotFound):
            await ctx.send("Не удалось найти указанного участника.")
            return

        if isinstance(error, commands.CommandNotFound):
            await ctx.send("Команда не найдена. Посмотри `/help`.")
            return

        log("COMMAND", f"Command error in '{ctx.command}': {error}")
        await ctx.send(f"Во время выполнения команды произошла ошибка: {error}")

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        """Send readable replies for slash-command failures."""
        if isinstance(error, app_commands.MissingPermissions):
            message = "Для этой команды нужны права администратора."
        elif isinstance(error, app_commands.CommandOnCooldown):
            message = f"Команда временно на паузе. Повтори через {error.retry_after:.1f} сек."
        elif isinstance(error, app_commands.CheckFailure):
            message = "У тебя нет доступа к этой команде."
        elif isinstance(error, app_commands.CommandInvokeError):
            log("APP_COMMAND", f"Slash command failed: {error.original}")
            message = f"Во время выполнения slash-команды произошла ошибка: {error.original}"
        else:
            log("APP_COMMAND", f"Unhandled slash command error: {error}")
            message = f"Во время выполнения slash-команды произошла ошибка: {error}"

        try:
            if interaction.response.is_done():
                await interaction.followup.send(message)
            else:
                await interaction.response.send_message(message)
        except Exception as send_error:
            log("APP_COMMAND", f"Failed to send slash-command error message: {send_error}")


def build_bot(app_config: AppConfig) -> TRCBot:
    """Create the configured bot instance."""
    repository = FirebaseRepository(
        app_config.firebase_key_path,
        app_config.database_url,
        app_config.firebase_service_account_json,
    )
    repository.initialize()
    role_resolver = RoleResolver(app_config)
    return TRCBot(app_config, repository, role_resolver)


def main() -> int:
    """Start the Discord bot with startup diagnostics and explicit exit codes."""
    base_dir = Path(__file__).resolve().parent
    app_config = load_config(base_dir)
    runtime_lock = SingleInstanceLock(base_dir / ".runtime" / "trc_bot.lock")

    if not app_config.token:
        log(
            "CONFIG",
            "Discord token not found. Set TOKEN in config.py or DISCORD_BOT_TOKEN in the environment.",
        )
        return EXIT_CONFIG_ERROR

    token_application_id = decode_application_id_from_token(app_config.token)
    if token_application_id:
        log("CONFIG", f"Application ID decoded from token: {token_application_id}")
        log(
            "CONFIG",
            "If PrivilegedIntentsRequired happens again, verify intents for this exact application in Discord Developer Portal.",
        )
    else:
        log(
            "CONFIG",
            "Could not decode the application ID from the token. If intents still fail, regenerate the token in Discord Developer Portal.",
        )

    try:
        runtime_lock.acquire()
        log("BOOT", "Single-instance runtime lock acquired.")
    except RuntimeError as error:
        log("BOOT", str(error))
        return EXIT_LOCK_ERROR

    try:
        bot = build_bot(app_config)
        bot.run(app_config.token, log_handler=None)
        return EXIT_OK
    except discord.PrivilegedIntentsRequired:
        log("DISCORD", "Discord rejected startup: PrivilegedIntentsRequired.")
        log(
            "DISCORD",
            "Enable Presence Intent, Server Members Intent, and Message Content Intent for this exact bot application.",
        )
        log(
            "DISCORD",
            "If the toggles are already enabled, you are very likely using a token from another application. Regenerate the token and replace the old one.",
        )
        return EXIT_DISCORD_SETUP_ERROR
    except discord.LoginFailure:
        log("DISCORD", "Discord rejected the token. Regenerate it and update config.py or the environment variable.")
        return EXIT_DISCORD_SETUP_ERROR
    except Exception as error:
        log("DISCORD", f"Bot stopped because of an unhandled error: {error}")
        return EXIT_RUNTIME_ERROR
    finally:
        runtime_lock.release()


if __name__ == "__main__":
    sys.exit(main())
