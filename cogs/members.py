from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.logger import log
from services.presentation import TRC_BLUE, TRC_GOLD, TRC_GREEN, TRC_RED, TrcCard, add_block, build_trc_card

if TYPE_CHECKING:
    from main import TRCBot


PROMPT_COOLDOWN_SECONDS = 3 * 60 * 60
ROBLOX_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,20}$")


@dataclass
class ProfilePromptState:
    fields: list[str]
    answers: dict[str, Any] = field(default_factory=dict)
    last_prompt_at: float = 0.0


def parse_bounty_text(raw_text: str) -> int | float:
    cleaned = raw_text.strip().lower().replace(" ", "").replace(",", ".").replace("_", "")
    if not cleaned:
        raise ValueError("empty")
    suffix_match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmb])", cleaned)
    if suffix_match:
        number = float(suffix_match.group(1))
        suffix = suffix_match.group(2)
        multiplier = {"k": 0.001, "m": 1, "b": 1000}[suffix]
        value = round(number * multiplier, 2)
        return int(value) if value.is_integer() else value
    plain_match = re.fullmatch(r"\d+(?:\.\d+)?", cleaned)
    if plain_match:
        value = float(cleaned)
        if value <= 0:
            raise ValueError("invalid")
        if value >= 1000:
            value = value / 1_000_000
        value = round(value, 2)
        return int(value) if value.is_integer() else value
    digits_only = re.sub(r"\D", "", cleaned)
    if digits_only:
        value = int(digits_only)
        if value <= 0:
            raise ValueError("invalid")
        if value >= 1000:
            value = value / 1_000_000
        value = round(float(value), 2)
        return int(value) if value.is_integer() else value
    raise ValueError("invalid")


class MembersCog(commands.Cog):
    def __init__(self, bot: TRCBot) -> None:
        self.bot = bot
        self._startup_scan_completed = False
        self.pending_profile_prompts: dict[int, ProfilePromptState] = {}
        self.prompt_backoff_until: dict[int, float] = {}
        self.profile_reminder_loop.start()

    def cog_unload(self) -> None:
        self.profile_reminder_loop.cancel()

    async def maybe_defer(self, ctx: commands.Context) -> None:
        if ctx.interaction is not None and not ctx.interaction.response.is_done():
            await ctx.defer()

    def user_can_manage(self, author: discord.abc.User | discord.Member) -> bool:
        return isinstance(author, discord.Member) and self.bot.has_management_access(author)

    def is_missing_text_value(self, value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return value.strip().casefold() in {"", "undefined", "none", "null", "pending"}
        return False

    def is_missing_bounty_value(self, value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str) and self.is_missing_text_value(value):
            return True
        try:
            return float(value) <= 0
        except (TypeError, ValueError):
            return True

    def is_valid_roblox_name(self, value: str) -> bool:
        return bool(ROBLOX_NAME_PATTERN.fullmatch(value.strip()))

    def get_missing_profile_fields(self, record: dict[str, Any]) -> list[str]:
        missing: list[str] = []
        if self.is_missing_text_value(record.get("rb")):
            missing.append("rb")
        if self.is_missing_bounty_value(record.get("bounty")):
            missing.append("bounty")
        return missing

    def serialize_prompt_state(self, state: ProfilePromptState) -> dict[str, Any]:
        return {"fields": list(state.fields), "answers": dict(state.answers), "last_prompt_at": int(state.last_prompt_at)}

    def deserialize_prompt_state(self, payload: dict[str, Any]) -> ProfilePromptState | None:
        raw_fields = payload.get("fields")
        if not isinstance(raw_fields, list):
            return None
        fields = [str(item).strip() for item in raw_fields if str(item).strip()]
        if not fields:
            return None
        answers = dict(payload.get("answers")) if isinstance(payload.get("answers"), dict) else {}
        return ProfilePromptState(fields=fields, answers=answers, last_prompt_at=float(payload.get("last_prompt_at") or 0.0))

    async def get_pending_state(self, member_id: int) -> ProfilePromptState | None:
        cached = self.pending_profile_prompts.get(member_id)
        if cached is not None and cached.fields:
            return cached
        stored = await self.bot.repository.get_profile_prompt_state(member_id)
        if not isinstance(stored, dict):
            return None
        state = self.deserialize_prompt_state(stored)
        if state is None:
            await self.bot.repository.delete_profile_prompt_state(member_id)
            return None
        self.pending_profile_prompts[member_id] = state
        return state

    async def persist_pending_state(self, member_id: int, state: ProfilePromptState | None) -> None:
        if state is None or not state.fields:
            self.pending_profile_prompts.pop(member_id, None)
            self.prompt_backoff_until.pop(member_id, None)
            await self.bot.repository.delete_profile_prompt_state(member_id)
            return
        self.pending_profile_prompts[member_id] = state
        await self.bot.repository.set_profile_prompt_state(member_id, self.serialize_prompt_state(state))

    async def refresh_pending_state(self, member_id: int, missing_fields: list[str]) -> ProfilePromptState | None:
        if not missing_fields:
            await self.persist_pending_state(member_id, None)
            return None
        state = await self.get_pending_state(member_id)
        if state is None:
            state = ProfilePromptState(fields=list(missing_fields))
            await self.persist_pending_state(member_id, state)
            return state
        unresolved = [field_name for field_name in state.fields if field_name not in state.answers]
        merged = list(unresolved)
        for field_name in missing_fields:
            if field_name not in state.answers and field_name not in merged:
                merged.append(field_name)
        state.fields = merged
        await self.persist_pending_state(member_id, state if state.fields else None)
        return state if state.fields else None

    def build_profile_question_card(self, state: ProfilePromptState, include_intro: bool) -> TrcCard:
        current_field = state.fields[0]
        card = build_trc_card(self.bot, "TRC | Обновление профиля", "Нужно уточнить пару полей, чтобы на сайте не было undefined.", color=TRC_BLUE if current_field == "rb" else TRC_GOLD, banner_key="profile")
        if include_intro:
            add_block(card.embed, "Почему я пишу", "В твоей записи TRC не хватает данных, и я хочу быстро это исправить.")
        if current_field == "rb":
            add_block(card.embed, "Что нужно сейчас", "Напиши свой ник в Roblox одним сообщением.")
            add_block(card.embed, "Пример", "`KrisRis` или `effectbutterfly`")
        else:
            add_block(card.embed, "Что нужно сейчас", "Напиши своё текущее Bounty.")
            add_block(card.embed, "Примеры", "`20`, `20.5`, `20M`, `24000000`")
        return card

    async def send_profile_question(self, user: discord.abc.Messageable, state: ProfilePromptState, include_intro: bool) -> None:
        card = self.build_profile_question_card(state, include_intro)
        await user.send(embed=card.embed, files=card.files)

    async def start_profile_completion(
        self,
        member: discord.abc.User | discord.Member,
        missing_fields: list[str],
        reason: str,
        *,
        force: bool = False,
    ) -> bool:
        state = await self.refresh_pending_state(member.id, missing_fields)
        if state is None:
            return False
        now = time.time()
        cooldown_until = max(self.prompt_backoff_until.get(member.id, 0.0), state.last_prompt_at + PROMPT_COOLDOWN_SECONDS)
        if not force and now < cooldown_until:
            log("MEMBERS", f"Skipping repeated DM prompt for {member.id}; cooldown is still active.")
            return False
        state.last_prompt_at = now
        self.prompt_backoff_until[member.id] = now + PROMPT_COOLDOWN_SECONDS
        await self.persist_pending_state(member.id, state)
        log("MEMBERS", f"Starting profile clarification for {member.id}; fields={state.fields}, reason={reason}.")
        try:
            await self.send_profile_question(member, state, True)
            return True
        except discord.Forbidden:
            log("MEMBERS", f"Cannot DM {member.id}; direct messages are closed.")
            return False
        except Exception as error:
            log("MEMBERS", f"Failed to start DM profile clarification for {member.id}: {error}")
            return False

    async def sync_member(self, member: discord.Member, reason: str) -> None:
        if member.bot or not self.bot.role_resolver.is_clan_member(member):
            return
        await self.bot.repository.ensure_member_active_record(member.id, member.display_name, None)
        record = await self.bot.repository.sync_member_profile(member.id, member.display_name, None)
        await self.start_profile_completion(member, self.get_missing_profile_fields(record), reason)

    async def scan_guild(self, guild: discord.Guild) -> None:
        await self.bot.ensure_guild_chunk(guild, label="member_scan")
        clan_members = [member for member in guild.members if not member.bot and self.bot.role_resolver.is_clan_member(member)]
        for member in clan_members:
            await self.sync_member(member, "guild_scan")
            await asyncio.sleep(0.02)

    async def reconcile_active_members(self, guilds: list[discord.Guild] | None = None) -> None:
        guild_member_lookup: dict[int, discord.Member] = {}
        for guild in guilds or list(self.bot.guilds):
            await self.bot.ensure_guild_chunk(guild, label="member_reconciliation")
            for member in guild.members:
                if not member.bot:
                    guild_member_lookup[member.id] = member
        members_data = await self.bot.repository.get_all_members()
        for member_id, record in members_data.items():
            if not isinstance(record, dict):
                continue
            try:
                numeric_member_id = int(member_id)
            except (TypeError, ValueError):
                continue
            member = guild_member_lookup.get(numeric_member_id)
            if member is None:
                archived_record = await self.bot.repository.archive_member(member_id, "left_server")
                if isinstance(archived_record, dict):
                    await self.persist_pending_state(numeric_member_id, None)
                continue
            if not self.bot.role_resolver.is_clan_member(member):
                archived_record = await self.bot.repository.archive_member(member_id, "removed_role")
                if isinstance(archived_record, dict):
                    await self.persist_pending_state(numeric_member_id, None)

    async def run_full_sync(self, trigger: str, guilds: list[discord.Guild] | None = None) -> None:
        log("MEMBERS", f"Starting full member sync, trigger={trigger}.")
        target_guilds = guilds or list(self.bot.guilds)
        for guild in target_guilds:
            await self.scan_guild(guild)
        await self.reconcile_active_members(target_guilds)
        log("MEMBERS", f"Full member sync completed, trigger={trigger}.")

    async def find_member_guild(self, user_id: int) -> discord.Guild | None:
        for guild in self.bot.guilds:
            member = guild.get_member(user_id)
            if member is None:
                await self.bot.ensure_guild_chunk(guild, label="find_member_guild")
                member = guild.get_member(user_id)
            if member is not None and not member.bot and self.bot.role_resolver.is_clan_member(member):
                return guild
        return None

    async def send_management_request_notification(self, guild: discord.Guild | None, request_record: dict[str, Any]) -> int:
        if guild is None:
            return 0
        await self.bot.ensure_guild_chunk(guild, label="profile_change_notification")
        recipients = [member for member in guild.members if not member.bot and self.bot.has_management_access(member)]
        request_id = str(request_record.get("request_id") or "unknown")
        requested_fields = request_record.get("requested_fields")
        lines = [f"• {key}: {value}" for key, value in requested_fields.items()] if isinstance(requested_fields, dict) else []
        sent_count = 0
        for recipient in recipients:
            try:
                card = build_trc_card(self.bot, "Новая заявка на изменение профиля", f"Игрок `{request_record.get('requested_by_name', 'Unknown')}` попросил обновить данные.", color=TRC_GOLD, banner_key="profile")
                add_block(card.embed, "ID заявки", request_id)
                add_block(card.embed, "Что хочет изменить", "\n".join(lines) if lines else "Нет данных")
                add_block(card.embed, "Как подтвердить", f"`/approve_profile_change {request_id}` или `/deny_profile_change {request_id}`")
                await recipient.send(embed=card.embed, files=card.files)
                sent_count += 1
            except Exception as error:
                log("MEMBERS", f"Failed to deliver profile change request to {recipient.display_name}: {error}")
        return sent_count

    async def restart_prompt_if_needed(self, user: discord.User) -> bool:
        active_record = await self.bot.repository.get_member(user.id)
        if not isinstance(active_record, dict):
            return False
        missing_fields = self.get_missing_profile_fields(active_record)
        if not missing_fields:
            return False
        await self.start_profile_completion(user, missing_fields, "reply_without_prompt_state", force=True)
        return True

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._startup_scan_completed:
            return
        self._startup_scan_completed = True
        await self.run_full_sync("startup")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        await self.sync_member(member, "member_join")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        archived_record = await self.bot.repository.archive_member(member.id, "left_server")
        if isinstance(archived_record, dict):
            await self.persist_pending_state(member.id, None)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is not None:
            return
        state = await self.get_pending_state(message.author.id)
        if state is None or not state.fields:
            await self.restart_prompt_if_needed(message.author)
            return
        current_field = state.fields[0]
        if current_field == "rb":
            roblox_name = message.content.strip()
            if not self.is_valid_roblox_name(roblox_name):
                card = build_trc_card(self.bot, "Не понял ник Roblox", "Напиши ник Roblox без лишних слов. Подходят латинские буквы, цифры и `_`.", color=TRC_RED, banner_key="profile")
                add_block(card.embed, "Пример", "`KrisRis` или `effectbutterfly`")
                await message.author.send(embed=card.embed, files=card.files)
                return
            state.answers["rb"] = roblox_name
        elif current_field == "bounty":
            try:
                state.answers["bounty"] = parse_bounty_text(message.content)
            except ValueError:
                card = build_trc_card(self.bot, "Не понял Bounty", "Попробуй один из форматов ниже.", color=TRC_RED, banner_key="profile")
                add_block(card.embed, "Подходящие примеры", "`20`, `20.5`, `20M`, `24000000`")
                await message.author.send(embed=card.embed, files=card.files)
                return
        state.fields.pop(0)
        if state.fields:
            await self.persist_pending_state(message.author.id, state)
            await self.send_profile_question(message.author, state, False)
            return
        updated_record = await self.bot.repository.set_member_fields(message.author.id, state.answers)
        await self.persist_pending_state(message.author.id, None)
        if updated_record is None:
            card = build_trc_card(self.bot, "Не удалось сохранить профиль", "База сейчас не приняла обновление. Попробуй чуть позже.", color=TRC_RED, banner_key="risk")
            await message.author.send(embed=card.embed, files=card.files)
            return
        card = build_trc_card(self.bot, "Профиль обновлён", "Я сохранил данные в базе TRC. На сайте больше не должно быть undefined в твоей карточке.", color=TRC_GREEN, banner_key="profile")
        await message.author.send(embed=card.embed, files=card.files)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        before_is_clan_member = self.bot.role_resolver.is_clan_member(before)
        after_is_clan_member = self.bot.role_resolver.is_clan_member(after)
        if not before_is_clan_member and after_is_clan_member:
            await self.sync_member(after, "clan_role_added")
            return
        if before_is_clan_member and after_is_clan_member:
            if before.display_name != after.display_name:
                await self.sync_member(after, "profile_changed")
            return
        if before_is_clan_member and not after_is_clan_member:
            await self.bot.repository.archive_member(after.id, "removed_role")
            await self.persist_pending_state(after.id, None)

    @tasks.loop(minutes=5)
    async def profile_reminder_loop(self) -> None:
        prompt_states = await self.bot.repository.get_all_profile_prompt_states()
        for member_id, payload in prompt_states.items():
            if not isinstance(payload, dict):
                continue
            try:
                numeric_member_id = int(member_id)
            except (TypeError, ValueError):
                continue
            state = self.deserialize_prompt_state(payload)
            if state is None:
                await self.bot.repository.delete_profile_prompt_state(member_id)
                continue
            if time.time() < state.last_prompt_at + PROMPT_COOLDOWN_SECONDS:
                continue
            user = self.bot.get_user(numeric_member_id)
            if user is None:
                try:
                    user = await self.bot.fetch_user(numeric_member_id)
                except Exception:
                    continue
            active_record = await self.bot.repository.get_member(numeric_member_id)
            if not isinstance(active_record, dict):
                await self.persist_pending_state(numeric_member_id, None)
                continue
            missing_fields = self.get_missing_profile_fields(active_record)
            if not missing_fields:
                await self.persist_pending_state(numeric_member_id, None)
                continue
            await self.start_profile_completion(user, missing_fields, "scheduled_reminder")

    @profile_reminder_loop.before_loop
    async def before_profile_reminder_loop(self) -> None:
        await self.bot.wait_until_ready()

    @commands.hybrid_command(name="sync_members_now", description="Пересканировать участников клана и сверить Firebase.", aliases=["sync"])
    @app_commands.guild_only()
    @commands.guild_only()
    async def sync_members_now(self, ctx: commands.Context) -> None:
        if not self.user_can_manage(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        card = build_trc_card(self.bot, "Синхронизация запущена", "Я начал пересканировать участников и приводить базу в порядок. Итог пришлю отдельным сообщением.", color=TRC_BLUE, banner_key="default")
        await ctx.send(embed=card.embed, files=card.files)
        if ctx.channel is None or ctx.guild is None:
            return
        self.bot.start_background_task(self.run_manual_sync_job(ctx.guild, ctx.channel, ctx.author.display_name), label=f"manual_sync_{ctx.author.id}")

    async def run_manual_sync_job(self, guild: discord.Guild, channel: discord.abc.Messageable, requester_name: str) -> None:
        try:
            await asyncio.wait_for(self.run_full_sync("manual_command", guilds=[guild]), timeout=90)
            card = build_trc_card(self.bot, "Синхронизация завершена", f"{requester_name}, я обновил участников и сверил данные с Firebase.", color=TRC_GREEN, banner_key="default")
            await channel.send(embed=card.embed, files=card.files)
        except asyncio.TimeoutError:
            card = build_trc_card(self.bot, "Синхронизация остановлена", f"{requester_name}, задача выполнялась слишком долго и была остановлена по таймауту.", color=TRC_GOLD, banner_key="risk")
            await channel.send(embed=card.embed, files=card.files)
        except Exception as error:
            log("MEMBERS", f"Manual sync job failed: {error}")
            card = build_trc_card(self.bot, "Синхронизация завершилась с ошибкой", f"{requester_name}, я не смог закончить задачу. Ошибка: {error}", color=TRC_RED, banner_key="risk")
            await channel.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(name="retry_missing_profiles", description="Повторно отправить анкету участникам, у которых не хватает данных.", aliases=["retryprofiles", "profile_retry"])
    @app_commands.describe(member="Если указать участника, бот перезапустит анкету только ему.")
    @app_commands.guild_only()
    @commands.guild_only()
    async def retry_missing_profiles(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        if not self.user_can_manage(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        members_data = await self.bot.repository.get_all_members()
        prompted_count = 0
        skipped_count = 0
        targets = [member] if member is not None else [guild_member for guild_member in ctx.guild.members if not guild_member.bot and self.bot.role_resolver.is_clan_member(guild_member)]
        for target in targets:
            record = members_data.get(str(target.id))
            if not isinstance(record, dict):
                skipped_count += 1
                continue
            missing_fields = self.get_missing_profile_fields(record)
            if not missing_fields:
                skipped_count += 1
                continue
            sent = await self.start_profile_completion(target, missing_fields, "manual_retry", force=True)
            prompted_count += int(sent)
            if not sent:
                skipped_count += 1
        card = build_trc_card(self.bot, "Анкеты перепроверены", "Я заново запустил уточнение профилей там, где это было нужно.", color=TRC_GREEN if prompted_count else TRC_GOLD, banner_key="profile")
        add_block(card.embed, "Кому заново отправил", str(prompted_count))
        add_block(card.embed, "Кого пропустил", str(skipped_count))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(name="resume_profile", description="Заново продолжить свою анкету, если бот ждёт данные для сайта.", aliases=["resume", "profile_resume"])
    async def resume_profile(self, ctx: commands.Context) -> None:
        await self.maybe_defer(ctx)
        active_record = await self.bot.repository.get_member(ctx.author.id)
        if not isinstance(active_record, dict):
            card = build_trc_card(self.bot, "Активной анкеты нет", "Сейчас для тебя нет незавершённой анкеты. Если роль участника уже выдали, попроси штаб запустить проверку ещё раз.", color=TRC_GOLD, banner_key="profile")
            await ctx.send(embed=card.embed, files=card.files)
            return
        missing_fields = self.get_missing_profile_fields(active_record)
        if not missing_fields:
            card = build_trc_card(self.bot, "Профиль уже заполнен", "У тебя уже есть основные данные в базе. Если хочешь что-то поменять, используй `/profile_change`.", color=TRC_GREEN, banner_key="profile")
            await ctx.send(embed=card.embed, files=card.files)
            return
        sent = await self.start_profile_completion(ctx.author, missing_fields, "resume_profile", force=True)
        card = build_trc_card(self.bot, "Анкета перезапущена" if sent else "Не удалось открыть личку", "Я заново отправил тебе вопрос в личные сообщения." if sent else "Не смог написать тебе в личку. Проверь, открыты ли DM от участников сервера.", color=TRC_GREEN if sent else TRC_RED, banner_key="profile")
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(name="profile_change", description="Отправить заявку на изменение Roblox ника и/или Bounty.", aliases=["change_profile", "update_profile"])
    @app_commands.describe(roblox="Новый ник Roblox", bounty="Новое Bounty: 20, 20.5, 20M, 24000000")
    async def profile_change(self, ctx: commands.Context, roblox: str | None = None, bounty: str | None = None) -> None:
        await self.maybe_defer(ctx)
        active_record = await self.bot.repository.get_member(ctx.author.id)
        if not isinstance(active_record, dict):
            card = build_trc_card(self.bot, "Записи в базе нет", "Сначала нужно, чтобы у тебя была активная запись участника TRC. Если ты уже в клане, попроси штаб выполнить синхронизацию.", color=TRC_GOLD, banner_key="profile")
            await ctx.send(embed=card.embed, files=card.files)
            return
        requested_fields: dict[str, Any] = {}
        if roblox:
            roblox_name = roblox.strip()
            if not self.is_valid_roblox_name(roblox_name):
                card = build_trc_card(self.bot, "Не понял ник Roblox", "Ник должен быть в латинице, без пробелов, длиной от 3 до 20 символов.", color=TRC_RED, banner_key="profile")
                await ctx.send(embed=card.embed, files=card.files)
                return
            requested_fields["rb"] = roblox_name
        if bounty:
            try:
                requested_fields["bounty"] = parse_bounty_text(bounty)
            except ValueError:
                card = build_trc_card(self.bot, "Не понял Bounty", "Используй один из форматов: `20`, `20.5`, `20M`, `24000000`.", color=TRC_RED, banner_key="profile")
                await ctx.send(embed=card.embed, files=card.files)
                return
        if not requested_fields:
            card = build_trc_card(self.bot, "Нечего менять", "Укажи хотя бы один параметр: новый Roblox ник или новое Bounty.", color=TRC_GOLD, banner_key="profile")
            await ctx.send(embed=card.embed, files=card.files)
            return
        guild = ctx.guild or await self.find_member_guild(ctx.author.id)
        request_record = await self.bot.repository.create_profile_change_request({"requested_by_id": str(ctx.author.id), "requested_by_name": ctx.author.display_name, "guild_id": str(guild.id) if guild is not None else "", "requested_fields": requested_fields, "current_fields": {"rb": active_record.get("rb", ""), "bounty": active_record.get("bounty", 0), "squad": active_record.get("squad", "unassigned")}})
        notifications_sent = await self.send_management_request_notification(guild, request_record)
        card = build_trc_card(self.bot, "Заявка отправлена", "Я сохранил запрос на изменение профиля. После подтверждения штабом данные обновятся автоматически.", color=TRC_GREEN, banner_key="profile")
        add_block(card.embed, "ID заявки", str(request_record.get("request_id") or "unknown"))
        add_block(card.embed, "Кому отправил уведомление", str(notifications_sent))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(name="profile_change_requests", description="Показать ожидающие заявки на изменение профиля.", aliases=["profile_requests", "requests_profile"])
    @app_commands.guild_only()
    @commands.guild_only()
    async def profile_change_requests(self, ctx: commands.Context) -> None:
        if not self.user_can_manage(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        requests = await self.bot.repository.get_profile_change_requests()
        pending_requests = [payload for payload in requests.values() if isinstance(payload, dict) and str(payload.get("status") or "pending") == "pending"]
        pending_requests.sort(key=lambda item: int(item.get("created_at") or 0), reverse=True)
        card = build_trc_card(self.bot, "Заявки на изменение профиля", "Список заявок, которые ещё ждут подтверждения.", color=TRC_BLUE if pending_requests else TRC_GOLD, banner_key="profile")
        if not pending_requests:
            add_block(card.embed, "Сейчас", "Ожидающих заявок нет.")
        else:
            lines = []
            for request in pending_requests[:10]:
                fields = request.get("requested_fields")
                bits = [f"{key}={value}" for key, value in fields.items()] if isinstance(fields, dict) else []
                lines.append(f"• `{request.get('request_id', 'unknown')}` — {request.get('requested_by_name', 'Unknown')} — {', '.join(bits) if bits else 'без данных'}")
            add_block(card.embed, "Ожидают сейчас", "\n".join(lines))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(name="approve_profile_change", description="Подтвердить заявку на изменение профиля.", aliases=["approve_profile", "profile_approve"])
    @app_commands.describe(request_id="ID заявки, который показал бот")
    @app_commands.guild_only()
    @commands.guild_only()
    async def approve_profile_change(self, ctx: commands.Context, request_id: str) -> None:
        if not self.user_can_manage(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        request_record = await self.bot.repository.get_profile_change_request(request_id.strip())
        if not isinstance(request_record, dict):
            await ctx.send("Не нашёл заявку с таким ID.")
            return
        if str(request_record.get("status") or "pending") != "pending":
            await ctx.send("Эта заявка уже обработана.")
            return
        requested_fields = request_record.get("requested_fields")
        if not isinstance(requested_fields, dict) or not requested_fields:
            await ctx.send("В заявке нет данных для обновления.")
            return
        member_id = int(request_record.get("requested_by_id") or 0)
        updated_record = await self.bot.repository.set_member_fields(member_id, requested_fields)
        if updated_record is None:
            await ctx.send("Не удалось применить изменения к базе.")
            return
        await self.bot.repository.update_profile_change_request(request_id.strip(), {"status": "approved", "reviewed_by_id": str(ctx.author.id), "reviewed_by_name": ctx.author.display_name, "review_decision": "approved"})
        try:
            user = self.bot.get_user(member_id) or await self.bot.fetch_user(member_id)
            card = build_trc_card(self.bot, "Заявка подтверждена", "Штаб подтвердил изменение профиля. Я уже обновил данные в базе TRC.", color=TRC_GREEN, banner_key="profile")
            await user.send(embed=card.embed, files=card.files)
        except Exception:
            pass
        card = build_trc_card(self.bot, "Заявка подтверждена", "Я применил изменения к профилю игрока.", color=TRC_GREEN, banner_key="profile")
        add_block(card.embed, "ID заявки", request_id.strip())
        add_block(card.embed, "Игрок", str(request_record.get("requested_by_name") or "Unknown"))
        await ctx.send(embed=card.embed, files=card.files)

    @commands.hybrid_command(name="deny_profile_change", description="Отклонить заявку на изменение профиля.", aliases=["deny_profile", "profile_deny"])
    @app_commands.describe(request_id="ID заявки, который показал бот", reason="Короткая причина отказа")
    @app_commands.guild_only()
    @commands.guild_only()
    async def deny_profile_change(self, ctx: commands.Context, request_id: str, *, reason: str | None = None) -> None:
        if not self.user_can_manage(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        request_record = await self.bot.repository.get_profile_change_request(request_id.strip())
        if not isinstance(request_record, dict):
            await ctx.send("Не нашёл заявку с таким ID.")
            return
        if str(request_record.get("status") or "pending") != "pending":
            await ctx.send("Эта заявка уже обработана.")
            return
        final_reason = reason.strip() if reason else "Причина не указана."
        await self.bot.repository.update_profile_change_request(request_id.strip(), {"status": "denied", "reviewed_by_id": str(ctx.author.id), "reviewed_by_name": ctx.author.display_name, "review_decision": "denied", "review_reason": final_reason})
        member_id = int(request_record.get("requested_by_id") or 0)
        try:
            user = self.bot.get_user(member_id) or await self.bot.fetch_user(member_id)
            card = build_trc_card(self.bot, "Заявка отклонена", "Штаб отклонил запрос на изменение профиля.", color=TRC_GOLD, banner_key="profile")
            add_block(card.embed, "Причина", final_reason)
            await user.send(embed=card.embed, files=card.files)
        except Exception:
            pass
        card = build_trc_card(self.bot, "Заявка отклонена", "Я отметил заявку как отклонённую.", color=TRC_GOLD, banner_key="profile")
        add_block(card.embed, "ID заявки", request_id.strip())
        add_block(card.embed, "Причина", final_reason)
        await ctx.send(embed=card.embed, files=card.files)


    @commands.hybrid_command(
        name="remind_profiles_now",
        description="Досрочно снова напомнить участникам заполнить данные для сайта.",
        aliases=["remindprofiles", "profiles_now"],
    )
    @app_commands.describe(member="Если указать участника, бот напомнит только ему.")
    @app_commands.guild_only()
    @commands.guild_only()
    async def remind_profiles_now(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        if not self.user_can_manage(ctx.author):
            await ctx.send("Эта команда доступна только администрации, штабу или вождям.")
            return
        await self.maybe_defer(ctx)
        members_data = await self.bot.repository.get_all_members()
        prompted_count = 0
        skipped_count = 0
        targets = [member] if member is not None else [guild_member for guild_member in ctx.guild.members if not guild_member.bot and self.bot.role_resolver.is_clan_member(guild_member)]
        for target in targets:
            record = members_data.get(str(target.id))
            if not isinstance(record, dict):
                skipped_count += 1
                continue
            missing_fields = self.get_missing_profile_fields(record)
            if not missing_fields:
                skipped_count += 1
                continue
            sent = await self.start_profile_completion(target, missing_fields, "manual_early_reminder", force=True)
            prompted_count += int(sent)
            if not sent:
                skipped_count += 1
        card = build_trc_card(
            self.bot,
            "Досрочное напоминание отправлено",
            "Я не ждал автоматического интервала и сразу снова написал тем, у кого не хватает данных для сайта.",
            color=TRC_GREEN if prompted_count else TRC_GOLD,
            banner_key="profile",
        )
        add_block(card.embed, "Кому отправил", str(prompted_count))
        add_block(card.embed, "Кого пропустил", str(skipped_count))
        await ctx.send(embed=card.embed, files=card.files)


async def setup(bot: TRCBot) -> None:
    await bot.add_cog(MembersCog(bot))
