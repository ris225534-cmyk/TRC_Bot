from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    import config as local_config
except ImportError:
    local_config = None


DEFAULT_DATABASE_URL = "https://analitic-541a7-default-rtdb.firebaseio.com/"
DEFAULT_CLAN_MEMBER_ROLE_NAMES = ("TRC Member", "Clan participants", "участник клана")
DEFAULT_CHIEF_ROLE_NAME = "Chief"
DEFAULT_SQUAD_ROLE_MAP = {
    "Emperors": "emperors",
    "Liders": "liders",
    "Destroyers": "destroyers",
    "Shadows": "shadows",
    "Recruits": "recruits",
}
DEFAULT_WAR_CONSOLE_CHANNEL_NAME = "war-console"
DEFAULT_WAR_LOGS_CHANNEL_NAME = "war-logs"
DEFAULT_WAR_STAFF_ROLE_NAMES = ("Leader", "Warlord", "Chief")
DEFAULT_MANAGEMENT_ROLE_NAMES = (
    "Owner",
    "Leader",
    "Warlord",
    "Chief",
    "Analyst",
    "Trainer",
    "Master",
    "Support",
)
DEFAULT_WAR_AUTO_CLOSE_HOURS = 72


@dataclass(slots=True)
class AppConfig:
    """Централизованная конфигурация бота."""

    base_dir: Path
    firebase_key_path: Path
    firebase_service_account_json: dict[str, Any] | None
    token: str
    prefix: str
    database_url: str
    clan_member_role_names: tuple[str, ...]
    chief_role_name: str
    squad_role_map: dict[str, str]
    missed_days_poll_minutes: int
    report_interval_hours: int
    report_check_minutes: int
    war_console_channel_name: str
    war_logs_channel_name: str
    war_staff_role_names: tuple[str, ...]
    management_role_names: tuple[str, ...]
    war_auto_close_hours: int


def _read_local_value(attribute_name: str) -> Any:
    if local_config is None:
        return None
    return getattr(local_config, attribute_name, None)


def get_text_value(attribute_name: str, env_name: str, default: str = "") -> str:
    """Возвращает строковое значение из env, затем из config.py и только потом дефолт."""
    from_environment = os.getenv(env_name)
    if from_environment:
        return from_environment.strip()

    from_config = _read_local_value(attribute_name)
    if from_config is None:
        return default

    value = str(from_config).strip()
    return value or default


def get_optional_text_value(attribute_name: str, env_name: str) -> str | None:
    """Возвращает строку, если значение задано, иначе None."""
    value = get_text_value(attribute_name, env_name, "").strip()
    return value or None


def get_int_value(attribute_name: str, env_name: str, default: int) -> int:
    """Возвращает целое число из env/config.py."""
    raw_value = os.getenv(env_name)
    if raw_value is None:
        config_value = _read_local_value(attribute_name)
        raw_value = str(config_value).strip() if config_value is not None else ""

    if not raw_value:
        return default

    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def get_name_tuple(attribute_name: str, env_name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Возвращает набор имён ролей из env или config.py."""
    from_environment = os.getenv(env_name)
    if from_environment:
        names = tuple(part.strip() for part in from_environment.split(",") if part.strip())
        return names or default

    from_config = _read_local_value(attribute_name)
    if from_config is None:
        return default

    if isinstance(from_config, str):
        value = from_config.strip()
        return (value,) if value else default

    if isinstance(from_config, (list, tuple, set)):
        names = tuple(str(part).strip() for part in from_config if str(part).strip())
        return names or default

    return default


def get_role_map(attribute_name: str, default: dict[str, str]) -> dict[str, str]:
    """Возвращает отображение role name -> squad key из config.py."""
    from_config = _read_local_value(attribute_name)
    if isinstance(from_config, dict):
        cleaned: dict[str, str] = {}
        for raw_key, raw_value in from_config.items():
            key = str(raw_key).strip()
            value = str(raw_value).strip()
            if key and value:
                cleaned[key] = value
        if cleaned:
            return cleaned
    return dict(default)


def load_firebase_service_account_json() -> dict[str, Any] | None:
    """Load Firebase service account JSON from environment when available."""
    raw_json = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    if raw_json:
        try:
            payload = json.loads(raw_json)
            return payload if isinstance(payload, dict) else None
        except json.JSONDecodeError:
            return None

    raw_base64 = os.getenv("FIREBASE_SERVICE_ACCOUNT_BASE64", "").strip()
    if raw_base64:
        try:
            decoded = base64.b64decode(raw_base64.encode("utf-8")).decode("utf-8")
            payload = json.loads(decoded)
            return payload if isinstance(payload, dict) else None
        except Exception:
            return None

    return None


def load_config(base_dir: Path) -> AppConfig:
    """Собирает итоговую конфигурацию приложения."""
    firebase_key_path = base_dir / "firebase_key.json"
    legacy_role_name = get_optional_text_value("ROLE_NAME", "TRC_ROLE_NAME")

    clan_member_role_names = list(
        get_name_tuple(
            "CLAN_MEMBER_ROLE_NAMES",
            "TRC_CLAN_MEMBER_ROLE_NAMES",
            DEFAULT_CLAN_MEMBER_ROLE_NAMES,
        )
    )

    if legacy_role_name and legacy_role_name not in clan_member_role_names:
        clan_member_role_names.append(legacy_role_name)

    return AppConfig(
        base_dir=base_dir,
        firebase_key_path=firebase_key_path,
        firebase_service_account_json=load_firebase_service_account_json(),
        token=get_text_value("TOKEN", "DISCORD_BOT_TOKEN"),
        prefix=get_text_value("PREFIX", "DISCORD_BOT_PREFIX", "/"),
        database_url=get_text_value("DATABASE_URL", "FIREBASE_DATABASE_URL", DEFAULT_DATABASE_URL),
        clan_member_role_names=tuple(clan_member_role_names),
        chief_role_name=get_text_value("CHIEF_ROLE_NAME", "TRC_CHIEF_ROLE_NAME", DEFAULT_CHIEF_ROLE_NAME),
        squad_role_map=get_role_map("SQUAD_ROLE_MAP", DEFAULT_SQUAD_ROLE_MAP),
        missed_days_poll_minutes=get_int_value("MISSED_DAYS_POLL_MINUTES", "TRC_MISSED_DAYS_POLL_MINUTES", 1),
        report_interval_hours=get_int_value("REPORT_INTERVAL_HOURS", "TRC_REPORT_INTERVAL_HOURS", 24),
        report_check_minutes=get_int_value("REPORT_CHECK_MINUTES", "TRC_REPORT_CHECK_MINUTES", 15),
        war_console_channel_name=get_text_value(
            "WAR_CONSOLE_CHANNEL_NAME",
            "TRC_WAR_CONSOLE_CHANNEL_NAME",
            DEFAULT_WAR_CONSOLE_CHANNEL_NAME,
        ),
        war_logs_channel_name=get_text_value(
            "WAR_LOGS_CHANNEL_NAME",
            "TRC_WAR_LOGS_CHANNEL_NAME",
            DEFAULT_WAR_LOGS_CHANNEL_NAME,
        ),
        war_staff_role_names=get_name_tuple(
            "WAR_STAFF_ROLE_NAMES",
            "TRC_WAR_STAFF_ROLE_NAMES",
            DEFAULT_WAR_STAFF_ROLE_NAMES,
        ),
        management_role_names=get_name_tuple(
            "MANAGEMENT_ROLE_NAMES",
            "TRC_MANAGEMENT_ROLE_NAMES",
            DEFAULT_MANAGEMENT_ROLE_NAMES,
        ),
        war_auto_close_hours=get_int_value(
            "WAR_AUTO_CLOSE_HOURS",
            "TRC_WAR_AUTO_CLOSE_HOURS",
            DEFAULT_WAR_AUTO_CLOSE_HOURS,
        ),
    )


def extract_project_id_from_database_url(database_url: str) -> str | None:
    """Извлекает project id из Firebase Realtime Database URL."""
    parsed = urlparse(database_url)
    host = parsed.netloc.lower()
    if not host:
        return None

    if "-default-rtdb" in host:
        return host.split("-default-rtdb", 1)[0]

    return host.split(".", 1)[0]


def load_service_account_project_id(firebase_key_path: Path) -> str | None:
    """Читает project_id из service account ключа Firebase."""
    if not firebase_key_path.exists():
        return None

    with firebase_key_path.open("r", encoding="utf-8") as source_file:
        key_payload = json.load(source_file)
    return key_payload.get("project_id")


def load_service_account_project_id_from_payload(payload: dict[str, Any] | None) -> str | None:
    """Read project_id from already-loaded Firebase service account JSON."""
    if not isinstance(payload, dict):
        return None
    project_id = payload.get("project_id")
    return str(project_id).strip() if project_id else None


def decode_application_id_from_token(token: str) -> str | None:
    """Декодирует первую часть Discord token, чтобы показать ID приложения."""
    try:
        prefix = token.split(".", 1)[0]
        padded_prefix = prefix + "=" * (-len(prefix) % 4)
        decoded_value = base64.urlsafe_b64decode(padded_prefix.encode("utf-8")).decode("utf-8")
        if decoded_value.isdigit():
            return decoded_value
    except Exception:
        return None
    return None
