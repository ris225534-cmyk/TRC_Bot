from __future__ import annotations

import re
from typing import Iterable

import discord

from services.configuration import AppConfig


def normalize_role_name(role_name: str) -> str:
    """Normalize a Discord role label for strict name matching."""
    cleaned = (
        role_name.replace("\u200b", "")
        .replace("\u200c", "")
        .replace("\u200d", "")
        .replace("\ufeff", "")
    )
    return re.sub(r"\s+", " ", cleaned.strip()).casefold()


class RoleResolver:
    """Resolve clan member roles, squad aliases, and Chief ownership."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._clan_member_names = {normalize_role_name(name) for name in config.clan_member_role_names}
        self._chief_name = normalize_role_name(config.chief_role_name)
        self._management_role_names = {
            normalize_role_name(name)
            for name in config.management_role_names
        }
        self._squad_role_names = {
            normalize_role_name(role_name)
            for role_name in config.squad_role_map
        }
        self._squad_role_map = {
            normalize_role_name(role_name): squad_name
            for role_name, squad_name in config.squad_role_map.items()
        }
        self._squad_display_map = {
            squad_name: role_name
            for role_name, squad_name in config.squad_role_map.items()
        }
        self._squad_alias_map: dict[str, str] = {}
        for role_name, squad_name in config.squad_role_map.items():
            self._squad_alias_map[normalize_role_name(role_name)] = squad_name
            self._squad_alias_map[normalize_role_name(squad_name)] = squad_name

    @property
    def squad_names(self) -> tuple[str, ...]:
        """Return canonical squad keys in a stable order."""
        return tuple(dict.fromkeys(self._squad_role_map.values()))

    def normalize_squad_name(self, squad_name: str | None) -> str | None:
        """Resolve a user-entered squad label or role name to the canonical squad key."""
        if squad_name is None:
            return None
        return self._squad_alias_map.get(normalize_role_name(squad_name))

    def get_squad_display_name(self, squad_name: str) -> str:
        """Return the Discord role display label for one canonical squad key."""
        return self._squad_display_map.get(squad_name, squad_name.title())

    def has_role_name(self, roles: Iterable[discord.Role], role_names: set[str]) -> bool:
        """Return True when the member has at least one role from the provided set."""
        return any(normalize_role_name(role.name) in role_names for role in roles)

    def get_normalized_role_names(self, member: discord.Member) -> set[str]:
        """Return normalized role names for one member."""
        return {normalize_role_name(role.name) for role in member.roles}

    def is_clan_member(self, member: discord.Member) -> bool:
        """Check whether the member belongs to the clan by role name."""
        return self.has_role_name(member.roles, self._clan_member_names)

    def is_chief(self, member: discord.Member) -> bool:
        """Check whether the member has the Chief role."""
        return any(normalize_role_name(role.name) == self._chief_name for role in member.roles)

    def get_member_squad(self, member: discord.Member) -> str | None:
        """Resolve a squad from the member's role labels."""
        for role in member.roles:
            squad_name = self._squad_role_map.get(normalize_role_name(role.name))
            if squad_name:
                return squad_name
        return None

    def get_chief_squads(self, member: discord.Member) -> tuple[str, ...]:
        """Return all squads governed by one member through Chief + squad roles."""
        normalized_roles = self.get_normalized_role_names(member)
        if self._chief_name not in normalized_roles:
            return ()

        squads: list[str] = []
        for normalized_role in normalized_roles:
            squad_name = self._squad_role_map.get(normalized_role)
            if squad_name and squad_name not in squads:
                squads.append(squad_name)
        return tuple(squads)

    def is_chief_of_squad(self, member: discord.Member, squad_name: str | None) -> bool:
        """Return True when the member has Chief and the requested squad role."""
        normalized_target = self.normalize_squad_name(squad_name)
        if normalized_target is None:
            return False
        return normalized_target in self.get_chief_squads(member)

    def has_management_access(self, member: discord.Member) -> bool:
        """Return True for administrator/staff roles that may manage clan systems."""
        permissions = member.guild_permissions
        if (
            permissions.administrator
            or permissions.manage_guild
            or permissions.manage_roles
            or permissions.manage_channels
            or permissions.moderate_members
        ):
            return True

        normalized_roles = self.get_normalized_role_names(member)
        if normalized_roles & self._management_role_names:
            return True

        return self._chief_name in normalized_roles

    def find_chiefs_for_squad(
        self,
        guild: discord.Guild,
        squad_name: str,
        members: Iterable[discord.Member] | None = None,
    ) -> list[discord.Member]:
        """Find every guild member who has both Chief and the target squad role."""
        normalized_target = self.normalize_squad_name(squad_name)
        if normalized_target is None:
            return []
        source_members = list(members) if members is not None else list(guild.members)
        chiefs: list[discord.Member] = []
        for member in source_members:
            if member.bot:
                continue
            if not self.is_chief_of_squad(member, normalized_target):
                continue
            chiefs.append(member)
        return chiefs
