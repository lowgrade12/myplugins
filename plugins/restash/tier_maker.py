"""Tier Maker placements as the user's own ratings.

Tier Maker (stash-tier-maker) keeps its boards in a SQLite file in its own plugin
folder, so a tier survives whatever happens to the native rating100. This module
only ever reads that file. An item's rating is the middle of its tier's score
range (S 90-100 -> 95): the tier is the opinion, while the order inside a tier is
often just the order things were added in.
"""
from __future__ import annotations
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from stashapi import log

KINDS = ("scenes", "performers", "studios")
SUPPORTED_VERSION = 1
_DB = "stash-tier-maker/data/tier-maker.sqlite3"


def find_database(plugins_dir: Path | None = None) -> Path | None:
    """Tier Maker's database next to Restash, or one folder down (plugins grouped
    by source). None when Tier Maker isn't installed or was never opened."""
    root = plugins_dir or Path(__file__).resolve().parent.parent
    for path in [root / _DB, *sorted(root.glob("*/" + _DB))]:
        if path.is_file():
            return path
    return None


def tier_ratings(tiers: list[dict]) -> dict[str, int]:
    """tier id -> rating100, the middle of the tier. `tiers` run from the top
    down, and each one reaches up to just below the tier above it."""
    out, high = {}, 100
    for tier in tiers:
        low = int(tier["low"])
        out[tier["id"]] = round((low + high) / 2)
        high = low - 1
    return out


def _uri(path: Path) -> str:
    """Read-only URI. Tier Maker's worker quits when idle and takes the write-ahead
    log with it; opening the file then needs a new one, which some SQLite builds
    refuse to a read-only connection and others leave behind in Tier Maker's
    folder. Without a log the file is complete, so it is read as it stands."""
    path = path.resolve()
    idle = not path.with_name(path.name + "-wal").exists()
    return path.as_uri() + "?mode=ro" + ("&immutable=1" if idle else "")


def load(settings, path: Path | None = None) -> dict[str, dict[str, int]]:
    """{'scenes': {id: rating100}, 'performers': {...}, 'studios': {...}}. Empty
    when turned off, not installed or unreadable: a run never fails over tiers."""
    out: dict[str, dict[str, int]] = {kind: {} for kind in KINDS}
    if settings.ignore_tier_maker:
        return out
    path = path or find_database()
    if path is None:
        return out
    try:
        with closing(sqlite3.connect(_uri(path), uri=True, timeout=5)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version != SUPPORTED_VERSION:
                log.warning(f"[Restash] Tier Maker database version {version} is not "
                            f"supported; scoring without your tiers.")
                return out
            db.execute("BEGIN")   # tiers and placements from the same moment
            found: dict[str, dict[str, int]] = {kind: {} for kind in KINDS}
            for kind, tiers in db.execute("SELECT kind, tiers FROM boards").fetchall():
                if kind not in found:
                    continue
                ratings = tier_ratings(json.loads(tiers))
                found[kind] = {
                    str(item): ratings[tier] for item, tier in db.execute(
                        "SELECT item, tier FROM active_placements WHERE kind = ?", (kind,))
                    if tier in ratings}
            return found
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
        log.warning(f"[Restash] could not read Tier Maker's tiers ({exc}); "
                    f"scoring without them.")
        return out


def describe(tiers: dict[str, dict[str, int]]) -> str:
    return ", ".join(f"{len(tiers[kind])} {kind}" for kind in KINDS)
