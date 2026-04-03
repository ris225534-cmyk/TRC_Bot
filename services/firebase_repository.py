from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import firebase_admin
from firebase_admin import credentials, db

from services.configuration import (
    extract_project_id_from_database_url,
    load_service_account_project_id,
    load_service_account_project_id_from_payload,
)
from services.logger import log


def utc_ms() -> int:
    """Return the current UTC timestamp in milliseconds."""
    return int(time.time() * 1000)


def safe_int(value: Any, default: int = 0) -> int:
    """Convert a value to int without raising."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def status_from_missed_days(missed_days: Any) -> str:
    """Return the site status derived from skips."""
    return "risk" if safe_int(missed_days) >= 4 else "active"


def resolve_member_skips(record: dict[str, Any]) -> int:
    """Treat site field `skips` as canonical and fall back to `missed_days`."""
    if "skips" in record:
        return safe_int(record.get("skips"))
    return safe_int(record.get("missed_days"))


def normalize_bounty_millions(value: Any) -> int | float:
    """Normalize bounty to the site's displayed millions format."""
    try:
        numeric_value = float(value)
    except (TypeError, ValueError):
        return 0

    if numeric_value <= 0:
        return 0

    if numeric_value >= 1000:
        numeric_value = numeric_value / 1_000_000

    numeric_value = round(numeric_value, 2)
    if numeric_value.is_integer():
        return int(numeric_value)
    return numeric_value


def squad_from_bounty(value: Any) -> str | None:
    """Derive the clan squad from bounty stored in millions."""
    bounty_millions = normalize_bounty_millions(value)
    if not bounty_millions:
        return None
    if bounty_millions >= 24:
        return "emperors"
    if bounty_millions >= 18:
        return "liders"
    if bounty_millions >= 12:
        return "destroyers"
    if bounty_millions >= 6:
        return "shadows"
    return "recruits"


class FirebaseRepository:
    """All Firebase Realtime Database access lives here."""

    def __init__(
        self,
        firebase_key_path: Path,
        database_url: str,
        service_account_json: dict[str, Any] | None = None,
    ) -> None:
        self.firebase_key_path = firebase_key_path
        self.database_url = database_url
        self.service_account_json = service_account_json

    def initialize(self) -> None:
        """Initialize Firebase Admin SDK and print diagnostics."""
        if self.service_account_json is None and not self.firebase_key_path.exists():
            raise FileNotFoundError(
                "Firebase key file not found and FIREBASE_SERVICE_ACCOUNT_JSON/FIREBASE_SERVICE_ACCOUNT_BASE64 is empty."
            )

        if self.service_account_json is not None:
            service_account_project_id = load_service_account_project_id_from_payload(self.service_account_json)
        else:
            service_account_project_id = load_service_account_project_id(self.firebase_key_path)

        database_project_id = extract_project_id_from_database_url(self.database_url)

        log("CONFIG", f"Firebase key project_id: {service_account_project_id or 'not found'}")
        log("CONFIG", f"Firebase database project_id from URL: {database_project_id or 'not found'}")

        if service_account_project_id and database_project_id:
            if service_account_project_id == database_project_id:
                log("CONFIG", "Firebase project sync confirmed.")
            else:
                log(
                    "WARNING",
                    "firebase_key.json project_id does not match DATABASE_URL. The site may be reading another database.",
                )

        try:
            try:
                firebase_admin.get_app()
            except ValueError:
                if self.service_account_json is not None:
                    credentials_object = credentials.Certificate(self.service_account_json)
                else:
                    credentials_object = credentials.Certificate(str(self.firebase_key_path))
                firebase_admin.initialize_app(credentials_object, {"databaseURL": self.database_url})

            preview = db.reference("members").get(shallow=True)
            preview_count = len(preview) if isinstance(preview, dict) else 0
            log("FIREBASE", f"SUCCESS: Firebase initialized for {self.database_url}")
            log("FIREBASE", f"Firebase response: members branch is reachable, records found: {preview_count}")
        except Exception as error:
            raise RuntimeError(f"Failed to initialize Firebase: {error}") from error

    async def get_all_members(self) -> dict[str, dict[str, Any]]:
        """Return the full members/ branch."""
        data = await asyncio.to_thread(lambda: db.reference("members").get())
        return data if isinstance(data, dict) else {}

    async def get_member(self, member_id: int | str) -> dict[str, Any] | None:
        """Return one active member record."""
        data = await asyncio.to_thread(lambda: db.reference(f"members/{member_id}").get())
        return data if isinstance(data, dict) else None

    async def get_archived_member(self, member_id: int | str) -> dict[str, Any] | None:
        """Return one archived member record."""
        data = await asyncio.to_thread(lambda: db.reference(f"members_archive/{member_id}").get())
        return data if isinstance(data, dict) else None

    async def archive_member(self, member_id: int | str, reason: str) -> dict[str, Any] | None:
        """Move an active member to members_archive or refresh archive metadata if already archived."""
        active_record = await self.get_member(member_id)
        if not isinstance(active_record, dict):
            archived_record = await self.get_archived_member(member_id)
            if not isinstance(archived_record, dict):
                return None

            refreshed_archive = dict(archived_record)
            refreshed_archive["membership_state"] = reason
            refreshed_archive["clan_member_active"] = False
            refreshed_archive["archivedAt"] = utc_ms()
            refreshed_archive["archiveReason"] = reason
            archive_path = f"members_archive/{member_id}"

            log("FIREBASE", f"Refreshing archive metadata: {archive_path}, reason={reason}")
            result = await asyncio.to_thread(lambda: db.reference(archive_path).set(refreshed_archive))
            log("FIREBASE", f"Archive metadata refresh completed: {result}")
            return result if isinstance(result, dict) else refreshed_archive

        archived_record = dict(active_record)
        archived_record["membership_state"] = reason
        archived_record["clan_member_active"] = False
        archived_record["archivedAt"] = utc_ms()
        archived_record["archiveReason"] = reason

        archive_path = f"members_archive/{member_id}"
        active_path = f"members/{member_id}"

        log("FIREBASE", f"Archiving member: {active_path} -> {archive_path}, reason={reason}")

        def writer() -> dict[str, Any]:
            db.reference(archive_path).set(archived_record)
            db.reference(active_path).delete()
            return archived_record

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"Archive completed: {result}")
        return result

    async def ensure_member_active_record(
        self,
        member_id: int | str,
        username: str,
        squad: str | None,
    ) -> dict[str, Any]:
        """Return an active record, restoring the archive first when it exists."""
        active_record = await self.get_member(member_id)
        if isinstance(active_record, dict):
            return active_record

        restored_record = await self.restore_archived_member(member_id, username, squad)
        if isinstance(restored_record, dict):
            return restored_record

        return await self.sync_member_profile(int(member_id), username, squad)

    async def restore_archived_member(
        self,
        member_id: int | str,
        username: str,
        squad: str | None,
    ) -> dict[str, Any] | None:
        """Restore an archived record back into members/ without losing old fields."""
        archived_record = await self.get_archived_member(member_id)
        if not isinstance(archived_record, dict):
            return None

        restored_record = dict(archived_record)
        restored_record["discord_id"] = str(member_id)
        restored_record["username"] = username
        restored_record["ds"] = username
        restored_record["bounty"] = normalize_bounty_millions(restored_record.get("bounty"))
        derived_squad = squad_from_bounty(restored_record.get("bounty"))
        if derived_squad:
            restored_record["squad"] = derived_squad
        elif squad:
            restored_record["squad"] = squad
        restored_record["membership_state"] = "active"
        restored_record["clan_member_active"] = True
        restored_record["restoredAt"] = utc_ms()

        archive_path = f"members_archive/{member_id}"
        active_path = f"members/{member_id}"

        log("FIREBASE", f"Restoring member from archive: {archive_path} -> {active_path}")

        def writer() -> dict[str, Any]:
            db.reference(active_path).set(restored_record)
            db.reference(archive_path).delete()
            return restored_record

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"Restore completed: {result}")
        return result

    async def sync_member_profile(self, member_id: int, username: str, squad: str | None) -> dict[str, Any]:
        """Create or sync one active member profile."""
        path = f"members/{member_id}"
        now = utc_ms()

        def transaction(current_value: Any) -> dict[str, Any]:
            current = dict(current_value or {})
            effective_skips = resolve_member_skips(current)

            current.setdefault("discord_id", str(member_id))
            current.setdefault("username", username)
            current.setdefault("messages_count", 0)
            current.setdefault("voice_time", 0)
            current.setdefault("missed_days", effective_skips)
            current.setdefault("skips", effective_skips)
            current.setdefault("last_active", now)
            current.setdefault("status", status_from_missed_days(effective_skips))
            current.setdefault("addedAt", now)
            current.setdefault("ds", username)
            current.setdefault("rb", "")
            current.setdefault("bounty", 0)
            current.setdefault("membership_state", "active")
            current.setdefault("clan_member_active", True)

            current["discord_id"] = str(member_id)
            current["username"] = username
            current["ds"] = username
            current["bounty"] = normalize_bounty_millions(current.get("bounty"))
            derived_squad = squad_from_bounty(current.get("bounty"))
            if derived_squad:
                current["squad"] = derived_squad
            elif squad and not current.get("squad"):
                current["squad"] = squad
            elif not current.get("squad"):
                current["squad"] = "unassigned"
            effective_skips = resolve_member_skips(current)
            current["skips"] = effective_skips
            current["missed_days"] = effective_skips
            current["status"] = status_from_missed_days(effective_skips)
            current["membership_state"] = "active"
            current["clan_member_active"] = True
            return current

        log("FIREBASE", f"Profile sync attempt: members/{member_id}")
        result = await asyncio.to_thread(lambda: db.reference(path).transaction(transaction))
        log("FIREBASE", f"Firebase response: {result}")
        return result if isinstance(result, dict) else {}

    async def touch_member_activity(
        self,
        member_id: int,
        username: str,
        squad: str | None,
        *,
        messages_delta: int = 0,
        voice_delta_seconds: int = 0,
        restore_from_archive: bool = True,
        create_if_missing: bool = True,
    ) -> dict[str, Any] | None:
        """Update activity in members/ with optional archive restore/create behavior."""
        active_record = await self.get_member(member_id)
        if not isinstance(active_record, dict) and restore_from_archive:
            active_record = await self.restore_archived_member(member_id, username, squad)
        if not isinstance(active_record, dict) and create_if_missing:
            active_record = await self.sync_member_profile(member_id, username, squad)
        if not isinstance(active_record, dict):
            log("FIREBASE", f"Skipping activity update because members/{member_id} does not exist.")
            return None

        path = f"members/{member_id}"
        now = utc_ms()

        def transaction(current_value: Any) -> dict[str, Any]:
            current = dict(current_value or {})
            effective_skips = resolve_member_skips(current)

            current.setdefault("discord_id", str(member_id))
            current.setdefault("username", username)
            current.setdefault("messages_count", 0)
            current.setdefault("voice_time", 0)
            current.setdefault("missed_days", effective_skips)
            current.setdefault("skips", effective_skips)
            current.setdefault("addedAt", now)
            current.setdefault("ds", username)
            current.setdefault("rb", "")
            current.setdefault("bounty", 0)
            current.setdefault("last_active", now)
            current.setdefault("membership_state", "active")
            current.setdefault("clan_member_active", True)

            current["discord_id"] = str(member_id)
            current["username"] = username
            current["ds"] = username
            current["bounty"] = normalize_bounty_millions(current.get("bounty"))
            derived_squad = squad_from_bounty(current.get("bounty"))
            if derived_squad:
                current["squad"] = derived_squad
            elif squad and not current.get("squad"):
                current["squad"] = squad
            elif not current.get("squad"):
                current["squad"] = "unassigned"
            current["messages_count"] = safe_int(current.get("messages_count")) + max(messages_delta, 0)
            current["voice_time"] = safe_int(current.get("voice_time")) + max(voice_delta_seconds, 0)
            current["last_active"] = now
            effective_skips = resolve_member_skips(current)
            current["skips"] = effective_skips
            current["missed_days"] = effective_skips
            current["status"] = status_from_missed_days(effective_skips)
            current["membership_state"] = "active"
            current["clan_member_active"] = True
            return current

        log(
            "FIREBASE",
            f"Activity write attempt: members/{member_id}, "
            f"messages_delta={messages_delta}, voice_delta_seconds={voice_delta_seconds}",
        )
        result = await asyncio.to_thread(lambda: db.reference(path).transaction(transaction))
        log("FIREBASE", f"Firebase response: {result}")
        return result if isinstance(result, dict) else {}

    async def touch_archived_member_activity(
        self,
        member_id: int | str,
        username: str,
        squad: str | None,
        *,
        messages_delta: int = 0,
        voice_delta_seconds: int = 0,
    ) -> dict[str, Any] | None:
        """Update activity inside members_archive/ without re-showing the user on the site."""
        archived_record = await self.get_archived_member(member_id)
        if not isinstance(archived_record, dict):
            log("FIREBASE", f"Skipping archived activity update because members_archive/{member_id} does not exist.")
            return None

        path = f"members_archive/{member_id}"
        now = utc_ms()

        def transaction(current_value: Any) -> dict[str, Any]:
            current = dict(current_value or {})
            effective_skips = resolve_member_skips(current)

            current.setdefault("discord_id", str(member_id))
            current.setdefault("username", username)
            current.setdefault("messages_count", 0)
            current.setdefault("voice_time", 0)
            current.setdefault("missed_days", effective_skips)
            current.setdefault("skips", effective_skips)
            current.setdefault("addedAt", now)
            current.setdefault("ds", username)
            current.setdefault("rb", "")
            current.setdefault("bounty", 0)
            current.setdefault("last_active", now)
            current.setdefault("membership_state", "removed_role")
            current.setdefault("clan_member_active", False)

            current["discord_id"] = str(member_id)
            current["username"] = username
            current["ds"] = username
            current["bounty"] = normalize_bounty_millions(current.get("bounty"))
            derived_squad = squad_from_bounty(current.get("bounty"))
            if derived_squad:
                current["squad"] = derived_squad
            elif squad and not current.get("squad"):
                current["squad"] = squad
            elif not current.get("squad"):
                current["squad"] = "unassigned"
            current["messages_count"] = safe_int(current.get("messages_count")) + max(messages_delta, 0)
            current["voice_time"] = safe_int(current.get("voice_time")) + max(voice_delta_seconds, 0)
            current["last_active"] = now
            effective_skips = resolve_member_skips(current)
            current["skips"] = effective_skips
            current["missed_days"] = effective_skips
            current["status"] = status_from_missed_days(effective_skips)
            current["clan_member_active"] = False
            current["archivedAt"] = current.get("archivedAt") or now
            return current

        log(
            "FIREBASE",
            f"Archived activity write attempt: members_archive/{member_id}, "
            f"messages_delta={messages_delta}, voice_delta_seconds={voice_delta_seconds}",
        )
        result = await asyncio.to_thread(lambda: db.reference(path).transaction(transaction))
        log("FIREBASE", f"Firebase response: {result}")
        return result if isinstance(result, dict) else {}

    async def set_member_fields(self, member_id: int | str, fields: dict[str, Any]) -> dict[str, Any] | None:
        """Update selected fields for an active member record."""
        path = f"members/{member_id}"
        normalized_fields = dict(fields)
        if "bounty" in normalized_fields:
            normalized_fields["bounty"] = normalize_bounty_millions(normalized_fields.get("bounty"))
            derived_squad = squad_from_bounty(normalized_fields.get("bounty"))
            if derived_squad:
                normalized_fields["squad"] = derived_squad

        log("FIREBASE", f"Targeted update attempt: {path} -> {normalized_fields}")

        def writer() -> Any:
            reference = db.reference(path)
            reference.update(normalized_fields)
            return reference.get()

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"Firebase response: {result}")
        return result if isinstance(result, dict) else None

    async def get_profile_prompt_state(self, member_id: int | str) -> dict[str, Any] | None:
        """Return one saved profile prompt state."""
        path = f"bot_state/profile_prompts/{member_id}"
        data = await asyncio.to_thread(lambda: db.reference(path).get())
        return data if isinstance(data, dict) else None

    async def get_all_profile_prompt_states(self) -> dict[str, dict[str, Any]]:
        """Return all saved profile prompt states."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/profile_prompts").get())
        return data if isinstance(data, dict) else {}

    async def set_profile_prompt_state(self, member_id: int | str, payload: dict[str, Any]) -> None:
        """Persist one profile prompt state so DM replies survive restarts."""
        path = f"bot_state/profile_prompts/{member_id}"
        final_payload = dict(payload)
        final_payload["updated_at"] = utc_ms()
        log("FIREBASE", f"Saving profile prompt state: {path}")
        await asyncio.to_thread(lambda: db.reference(path).set(final_payload))

    async def delete_profile_prompt_state(self, member_id: int | str) -> None:
        """Delete one saved profile prompt state."""
        path = f"bot_state/profile_prompts/{member_id}"
        log("FIREBASE", f"Deleting profile prompt state: {path}")
        await asyncio.to_thread(lambda: db.reference(path).delete())

    async def get_missed_days_watch_state(self) -> dict[str, dict[str, Any]]:
        """Read the internal cache for risk warning tracking."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/missed_days_watch").get())
        return data if isinstance(data, dict) else {}

    async def update_missed_days_watch_state(self, updates: dict[str, dict[str, Any]]) -> None:
        """Save the internal cache for risk warning tracking."""
        if not updates:
            return
        log("FIREBASE", f"Writing missed_days watch state: {updates}")
        await asyncio.to_thread(lambda: db.reference("bot_state/missed_days_watch").update(updates))

    async def get_report_dispatch_state(self) -> dict[str, Any]:
        """Return service state for daily report dispatch."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/reporting/daily_reports").get())
        return data if isinstance(data, dict) else {}

    async def set_report_dispatch_state(self, payload: dict[str, Any]) -> None:
        """Store service state for daily report dispatch."""
        log("FIREBASE", f"Writing report dispatch state: {payload}")
        await asyncio.to_thread(lambda: db.reference("bot_state/reporting/daily_reports").update(payload))

    async def save_report_snapshot(self, guild_id: int, squad_name: str, payload: dict[str, Any]) -> None:
        """Store report history for future analytics and audit."""
        path = f"bot_state/report_history/{guild_id}/{squad_name}"
        log("FIREBASE", f"Saving report snapshot: {path}")
        await asyncio.to_thread(lambda: db.reference(path).push(payload))

    async def create_profile_change_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a profile change request awaiting staff approval."""
        base_payload = dict(payload)
        now = utc_ms()
        base_payload.setdefault("created_at", now)
        base_payload.setdefault("updated_at", now)
        base_payload.setdefault("status", "pending")

        def writer() -> dict[str, Any]:
            collection = db.reference("bot_state/profile_change_requests")
            new_ref = collection.push()
            request_id = str(new_ref.key)
            record = dict(base_payload)
            record["request_id"] = request_id
            new_ref.set(record)
            return record

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"Profile change request created: {result.get('request_id')}")
        return result

    async def get_profile_change_requests(self) -> dict[str, dict[str, Any]]:
        """Return all profile change requests."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/profile_change_requests").get())
        return data if isinstance(data, dict) else {}

    async def get_profile_change_request(self, request_id: str) -> dict[str, Any] | None:
        """Return one profile change request."""
        data = await asyncio.to_thread(lambda: db.reference(f"bot_state/profile_change_requests/{request_id}").get())
        return data if isinstance(data, dict) else None

    async def update_profile_change_request(self, request_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        """Update selected fields of one profile change request."""
        path = f"bot_state/profile_change_requests/{request_id}"
        normalized_fields = dict(fields)
        normalized_fields["updated_at"] = utc_ms()
        log("FIREBASE", f"Profile change request update: {path} -> {normalized_fields}")

        def writer() -> Any:
            reference = db.reference(path)
            reference.update(normalized_fields)
            return reference.get()

        result = await asyncio.to_thread(writer)
        return result if isinstance(result, dict) else None

    async def get_reputation_profile(self, member_id: int | str) -> dict[str, Any] | None:
        """Return one rice reputation profile."""
        data = await asyncio.to_thread(lambda: db.reference(f"bot_state/reputation/users/{member_id}").get())
        return data if isinstance(data, dict) else None

    async def get_all_reputation_profiles(self) -> dict[str, dict[str, Any]]:
        """Return all rice reputation profiles."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/reputation/users").get())
        return data if isinstance(data, dict) else {}

    async def get_reputation_gift_state(self, member_id: int | str) -> dict[str, Any] | None:
        """Return last gift cooldown state for one giver."""
        data = await asyncio.to_thread(lambda: db.reference(f"bot_state/reputation/gift_state/{member_id}").get())
        return data if isinstance(data, dict) else None

    async def grant_reputation(
        self,
        *,
        giver_id: int,
        giver_name: str,
        receiver_id: int,
        receiver_name: str,
        amount: int,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Award rice reputation and update both giver and receiver records."""
        now = utc_ms()
        normalized_reason = (reason or "").strip()

        def update_user_profile(
            member_id: int,
            display_name: str,
            *,
            rep_delta: int = 0,
            given_delta: int = 0,
            received_delta: int = 0,
        ) -> dict[str, Any]:
            path = f"bot_state/reputation/users/{member_id}"

            def transaction(current_value: Any) -> dict[str, Any]:
                current = dict(current_value or {})
                current.setdefault("member_id", str(member_id))
                current.setdefault("display_name", display_name)
                current.setdefault("rep", 0)
                current.setdefault("given_total", 0)
                current.setdefault("received_total", 0)
                current.setdefault("created_at", now)
                current["member_id"] = str(member_id)
                current["display_name"] = display_name
                current["rep"] = max(0, safe_int(current.get("rep")) + rep_delta)
                current["given_total"] = max(0, safe_int(current.get("given_total")) + given_delta)
                current["received_total"] = max(0, safe_int(current.get("received_total")) + received_delta)
                current["updated_at"] = now
                if rep_delta > 0:
                    current["last_received_at"] = now
                if given_delta > 0:
                    current["last_given_at"] = now
                return current

            return db.reference(path).transaction(transaction)

        def writer() -> dict[str, Any]:
            giver_profile = update_user_profile(giver_id, giver_name, given_delta=amount)
            receiver_profile = update_user_profile(
                receiver_id,
                receiver_name,
                rep_delta=amount,
                received_delta=amount,
            )

            gift_state = {
                "giver_id": str(giver_id),
                "giver_name": giver_name,
                "last_given_at": now,
                "last_target_id": str(receiver_id),
                "last_target_name": receiver_name,
                "last_amount": amount,
                "updated_at": now,
            }
            if normalized_reason:
                gift_state["last_reason"] = normalized_reason

            db.reference(f"bot_state/reputation/gift_state/{giver_id}").set(gift_state)

            history_ref = db.reference("bot_state/reputation/history").push()
            history_id = str(history_ref.key)
            history_payload = {
                "history_id": history_id,
                "giver_id": str(giver_id),
                "giver_name": giver_name,
                "receiver_id": str(receiver_id),
                "receiver_name": receiver_name,
                "amount": amount,
                "created_at": now,
            }
            if normalized_reason:
                history_payload["reason"] = normalized_reason
            history_ref.set(history_payload)

            return {
                "giver_profile": giver_profile,
                "receiver_profile": receiver_profile,
                "gift_state": gift_state,
                "history": history_payload,
            }

        result = await asyncio.to_thread(writer)
        log(
            "FIREBASE",
            f"Rice reputation granted: {giver_name} -> {receiver_name}, amount={amount}, reason={normalized_reason or 'none'}",
        )
        return result

    async def create_war_ticket(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create one war-system ticket entry and return the saved record with ticket_id."""
        base_payload = dict(payload)
        now = utc_ms()
        base_payload.setdefault("created_at", now)
        base_payload.setdefault("updated_at", now)
        base_payload.setdefault("status", "OPEN")

        def writer() -> dict[str, Any]:
            collection = db.reference("bot_state/war/tickets")
            new_ref = collection.push()
            ticket_id = str(new_ref.key)
            record = dict(base_payload)
            record["ticket_id"] = ticket_id
            new_ref.set(record)
            return record

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"WAR ticket created: {result.get('ticket_id')} ({result.get('ticket_type')})")
        return result

    async def get_war_tickets(self) -> dict[str, dict[str, Any]]:
        """Return all war-system tickets indexed by ticket_id."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/war/tickets").get())
        return data if isinstance(data, dict) else {}

    async def get_war_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        """Return one war-system ticket record."""
        data = await asyncio.to_thread(lambda: db.reference(f"bot_state/war/tickets/{ticket_id}").get())
        return data if isinstance(data, dict) else None

    async def update_war_ticket(self, ticket_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        """Update selected fields of a war-system ticket and return the full record."""
        normalized_fields = dict(fields)
        normalized_fields["updated_at"] = utc_ms()
        path = f"bot_state/war/tickets/{ticket_id}"
        log("FIREBASE", f"WAR ticket update: {path} -> {normalized_fields}")

        def writer() -> Any:
            reference = db.reference(path)
            reference.update(normalized_fields)
            return reference.get()

        result = await asyncio.to_thread(writer)
        return result if isinstance(result, dict) else None

    async def append_war_history(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Append one WAR history item for audit and timeline rendering."""
        record = dict(payload)
        record.setdefault("created_at", utc_ms())

        def writer() -> dict[str, Any]:
            collection = db.reference("bot_state/war/history")
            new_ref = collection.push()
            history_id = str(new_ref.key)
            final_record = dict(record)
            final_record["history_id"] = history_id
            new_ref.set(final_record)
            return final_record

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"WAR history appended: {result.get('history_id')}")
        return result

    async def get_war_history(self) -> list[dict[str, Any]]:
        """Return WAR history sorted from newest to oldest."""
        raw_data = await asyncio.to_thread(lambda: db.reference("bot_state/war/history").get())
        if not isinstance(raw_data, dict):
            return []

        records: list[dict[str, Any]] = []
        for history_id, payload in raw_data.items():
            if not isinstance(payload, dict):
                continue
            record = dict(payload)
            record.setdefault("history_id", str(history_id))
            records.append(record)

        records.sort(key=lambda item: safe_int(item.get("created_at")), reverse=True)
        return records

    async def delete_war_history_item(self, history_id: str) -> bool:
        """Delete one history row from the WAR audit log."""
        path = f"bot_state/war/history/{history_id}"
        existing = await asyncio.to_thread(lambda: db.reference(path).get())
        if not isinstance(existing, dict):
            return False
        log("FIREBASE", f"Deleting WAR history item: {path}")
        await asyncio.to_thread(lambda: db.reference(path).delete())
        return True

    async def delete_war_history_by_ticket(self, ticket_id: str) -> int:
        """Delete every history row tied to one ticket."""
        raw_data = await asyncio.to_thread(lambda: db.reference("bot_state/war/history").get())
        if not isinstance(raw_data, dict):
            return 0

        deleted_count = 0

        def writer() -> int:
            nonlocal deleted_count
            for history_id, payload in raw_data.items():
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("ticket_id") or "") != ticket_id:
                    continue
                db.reference(f"bot_state/war/history/{history_id}").delete()
                deleted_count += 1
            return deleted_count

        result = await asyncio.to_thread(writer)
        log("FIREBASE", f"Deleted {result} WAR history rows for ticket {ticket_id}")
        return result

    async def delete_war_ticket(self, ticket_id: str) -> bool:
        """Delete one WAR ticket from the database."""
        path = f"bot_state/war/tickets/{ticket_id}"
        existing = await asyncio.to_thread(lambda: db.reference(path).get())
        if not isinstance(existing, dict):
            return False
        log("FIREBASE", f"Deleting WAR ticket: {path}")
        await asyncio.to_thread(lambda: db.reference(path).delete())
        return True

    async def get_war_stats(self) -> dict[str, Any]:
        """Return global clan war statistics."""
        data = await asyncio.to_thread(lambda: db.reference("bot_state/war/stats").get())
        if not isinstance(data, dict):
            return {
                "total_wars": 0,
                "wins": 0,
                "losses": 0,
                "reputation": 0,
                "updated_at": 0,
            }

        return {
            "total_wars": safe_int(data.get("total_wars")),
            "wins": safe_int(data.get("wins")),
            "losses": safe_int(data.get("losses")),
            "reputation": safe_int(data.get("reputation")),
            "updated_at": safe_int(data.get("updated_at")),
        }

    async def update_war_stats(
        self,
        *,
        delta_total_wars: int = 0,
        delta_wins: int = 0,
        delta_losses: int = 0,
        delta_reputation: int = 0,
    ) -> dict[str, Any]:
        """Increment WAR statistics atomically."""
        path = "bot_state/war/stats"
        now = utc_ms()

        def transaction(current_value: Any) -> dict[str, Any]:
            current = dict(current_value or {})
            current["total_wars"] = max(0, safe_int(current.get("total_wars")) + delta_total_wars)
            current["wins"] = max(0, safe_int(current.get("wins")) + delta_wins)
            current["losses"] = max(0, safe_int(current.get("losses")) + delta_losses)
            current["reputation"] = safe_int(current.get("reputation")) + delta_reputation
            current["updated_at"] = now
            return current

        result = await asyncio.to_thread(lambda: db.reference(path).transaction(transaction))
        log("FIREBASE", f"WAR stats updated: {result}")
        return result if isinstance(result, dict) else {
            "total_wars": 0,
            "wins": 0,
            "losses": 0,
            "reputation": 0,
            "updated_at": now,
        }
