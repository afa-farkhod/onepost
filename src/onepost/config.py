"""
Load and validate the destination list, and work out who a post goes to

Every destination is a 1:1 private channel with a partner (validator, RPC operator,
exchange). Public announcement channels are posted to by hand, so they are not
supported here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

PLATFORMS = ("telegram", "slack")

# Selects every destination, whatever its groups. Reserved: no group or id may use it.
ALL = "all"

_TARGET_FORMATS = {
    "telegram": (r"-?\d+", "a numeric chat ID such as -1001234567890"),
    "slack": (r"[A-Z0-9]+", "a channel ID such as C0123ABCDEF"),
}


class ConfigError(Exception):
    """
    The configuration, or a request made against it, is not usable
    """


@dataclass(frozen=True)
class Destination:
    id: str
    platform: str
    target: str
    groups: tuple[str, ...]


@dataclass(frozen=True)
class PostType:
    name: str
    groups: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    destinations: tuple[Destination, ...]
    post_types: dict[str, PostType]

    def destination(self, dest_id: str) -> Destination | None:
        return next((d for d in self.destinations if d.id == dest_id), None)

    @property
    def groups(self) -> set[str]:
        return {g for d in self.destinations for g in d.groups}


def load_config(path: Path) -> Config:
    if not path.exists():
        raise ConfigError(
            f"{path} not found. Copy config.example.yaml to {path.name} and fill it in."
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must be a mapping with 'destinations' and 'post_types'.")

    destinations = tuple(_parse_destination(d) for d in raw.get("destinations") or [])
    post_types = {
        name: _parse_post_type(name, value)
        for name, value in (raw.get("post_types") or {}).items()
    }
    config = Config(destinations, post_types)
    _validate(config)
    return config


def _parse_destination(raw: object) -> Destination:
    if not isinstance(raw, dict) or not raw.get("id"):
        raise ConfigError(f"Every destination needs an 'id'; got: {raw!r}")
    dest_id = str(raw["id"])

    if "visibility" in raw:
        raise ConfigError(
            f"Destination '{dest_id}': remove 'visibility'. Only 1:1 private channels are "
            "supported; post to public announcement channels by hand."
        )
    known = {"id", "platform", "target", "groups"}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"Destination '{dest_id}' has unknown fields: {sorted(unknown)}")

    platform = raw.get("platform")
    if platform not in PLATFORMS:
        raise ConfigError(f"Destination '{dest_id}': platform must be one of {PLATFORMS}.")

    target = str(raw.get("target", ""))
    pattern, description = _TARGET_FORMATS[platform]
    if not re.fullmatch(pattern, target):
        raise ConfigError(f"Destination '{dest_id}': target must be {description}; got '{target}'.")

    groups = raw.get("groups") or []
    if not isinstance(groups, list) or not groups:
        raise ConfigError(f"Destination '{dest_id}' needs a list of 'groups'.")

    return Destination(dest_id, platform, target, tuple(map(str, groups)))


def _parse_post_type(name: str, raw: object) -> PostType:
    if isinstance(raw, list):
        return PostType(name, tuple(map(str, raw)))
    raise ConfigError(f"Post type '{name}' must be a list of groups.")


def _validate(config: Config) -> None:
    ids = [d.id for d in config.destinations]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ConfigError(f"Duplicate destination ids: {duplicates}")

    addresses = [(d.platform, d.target) for d in config.destinations]
    repeated = sorted({f"{p}:{t}" for p, t in addresses if addresses.count((p, t)) > 1})
    if repeated:
        raise ConfigError(f"The same channel is listed more than once: {repeated}")

    clashes = sorted(config.groups & set(ids))
    if clashes:
        raise ConfigError(f"Names used as both a group and a destination id: {clashes}")

    if ALL in config.groups or ALL in ids:
        raise ConfigError(f"'{ALL}' is reserved for every destination; rename that group or id.")

    for post_type in config.post_types.values():
        unknown = sorted(set(post_type.groups) - config.groups - {ALL})
        if unknown:
            raise ConfigError(f"Post type '{post_type.name}' uses unknown groups: {unknown}")


def _matches(dest: Destination, names: set[str]) -> bool:
    return ALL in names or dest.id in names or bool(set(dest.groups) & names)


def resolve_targets(
    config: Config,
    post_type: str | None,
    to: list[str] | None = None,
    exclude: list[str] | None = None,
) -> list[Destination]:
    """
    Return destinations in config order: (type groups + --to) minus --exclude
    The name "all" selects every destination
    """
    selectors = set(to or [])
    if post_type is not None:
        type_ = config.post_types.get(post_type)
        if type_ is None:
            raise ConfigError(
                f"Unknown post type '{post_type}'. Available: {sorted(config.post_types)}"
            )
        selectors |= set(type_.groups)
    if not selectors:
        raise ConfigError("Say who should receive this: use --type and/or --to.")

    ids = {d.id for d in config.destinations}
    excluded = set(exclude or [])
    if ALL in excluded:
        raise ConfigError(f"--exclude {ALL} would leave nobody to send to.")
    unknown = sorted((selectors | excluded) - ids - config.groups - {ALL})
    if unknown:
        raise ConfigError(f"Unknown groups or destinations: {unknown}")

    targets = [
        d for d in config.destinations if _matches(d, selectors) and not _matches(d, excluded)
    ]
    if not targets:
        raise ConfigError("That selection matches no destinations.")
    return targets
