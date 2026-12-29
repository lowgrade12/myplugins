"""Tier Tagger: bulk placement for Tier Maker.

tierTagger.js calls this with the cards selected in a Stash list, or from the page
that moves performers whose HotOrNot rating left their tier. Every change goes through
Tier Maker's own "setTier" operation, the one its tier picker uses on detail pages.
Nothing in Stash is edited, so no other plugin's update hooks run, and Tier Maker's
database is only read, to back it up.
"""
import json
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

import stashapi.log as log
from stashapi.stashapp import StashInterface

TIER_MAKER = "stash-tier-maker"
KINDS = ("scenes", "performers", "studios")
KEEP_BACKUPS = 10
BACKUP_EVERY = 600   # seconds; clicks in quick succession share one backup
STALE = "The board changed"

HERE = Path(__file__).resolve().parent


class TierMakerError(Exception):
    pass


class Placer:
    def __init__(self, stash, kind, tier, move=False):
        if kind not in KINDS:
            raise TierMakerError(f"Unknown board: {kind}")
        self.stash, self.kind, self.tier, self.move = stash, kind, tier, move

    def tier_maker(self, op, **args):
        reply = self.stash.call_GQL(
            "mutation($id: ID!, $args: Map!) { runPluginOperation(plugin_id: $id, args: $args) }",
            {"id": TIER_MAKER, "args": {"op": op, "kind": self.kind, **args}},
        )
        result = (reply or {}).get("runPluginOperation")
        if isinstance(result, str):
            result = json.loads(result)
        if not isinstance(result, dict):
            raise TierMakerError("Tier Maker did not answer. Is it installed and enabled?")
        if result.get("error"):
            raise TierMakerError(result["error"])
        return result

    def run(self, items, backup):
        """{placed, same, kept[, error]}: item IDs by outcome. `same` already had
        the tier and keep their position; `kept` have another tier and stay there."""
        out = {"placed": [], "same": [], "kept": []}
        backed_up = False
        try:
            for item in items:
                outcome = None
                for _ in range(5):
                    # Read each time: the item may have been placed since.
                    board = self.tier_maker("rankContext", item=item, includeLists=True)
                    if not any(t["id"] == self.tier for t in board["tiers"]):
                        raise TierMakerError("That tier no longer exists. Reload the page.")
                    if board["tier"] == self.tier:
                        outcome = "same"
                    elif board["tier"] and not self.move:
                        outcome = "kept"
                    else:
                        if not backed_up:
                            backup()
                            backed_up = True
                        try:
                            self.tier_maker("setTier", item=item, tier=self.tier, rev=board["rev"])
                            outcome = "placed"
                        except TierMakerError as exc:
                            if not str(exc).startswith(STALE):
                                raise
                    if outcome:
                        break
                if not outcome:
                    raise TierMakerError("Tier Maker's board keeps changing. Close it and try again.")
                out[outcome].append(item)
        except Exception as exc:
            # Report what was already placed along with the error.
            log.error(str(exc))
            out["error"] = str(exc)
        return out


class Sync:
    """Performers whose rating, changed by HotOrNot battles, no longer fits their tier."""

    KIND = "performers"

    def __init__(self, stash):
        self.stash = stash
        self.placer = Placer(stash, self.KIND, None)

    def mismatches(self, only=None):
        """[{id, name, disambiguation, from, to, tier, rating, past, battles, last}],
        highest rating first. `past` is how many points the rating is outside the tier."""
        # A plain read of the whole board, the one Tier Maker's own page starts with.
        board = self.placer.tier_maker("library", view="all", snapshot=True)["snapshot"]
        ranges, high = {}, 100
        for tier in board["tiers"]:      # from the top down
            ranges[tier["id"]] = (tier, tier["low"], high)
            high = tier["low"] - 1
        placed = {str(i): tier for tier, ids in board["rows"].items() for i in ids}
        if only is not None:
            placed = {i: placed[i] for i in only if i in placed}
        if not placed:
            return []
        found = self.stash.call_GQL(
            "query($ids: [ID!]) { findPerformers(ids: $ids, filter: {per_page: -1}) "
            "{ performers { id name disambiguation rating100 custom_fields } } }",
            {"ids": list(placed)})["findPerformers"]["performers"]
        out = []
        for performer in found:
            rating, stats = performer["rating100"], battle_stats(performer)
            if not rating or not stats["battles"]:
                continue
            tier, low, high = ranges[placed[str(performer["id"])]]
            if low <= rating <= high:
                continue
            target = next(t for t, lowest, _ in ranges.values() if rating >= lowest)
            out.append({"id": str(performer["id"]), "name": performer["name"],
                        "disambiguation": performer["disambiguation"] or "",
                        "from": tier["name"], "to": target["name"], "tier": target["id"], "rating": rating,
                        "past": low - rating if rating < low else rating - high, **stats})
        return sorted(out, key=lambda row: (-row["rating"], int(row["id"])))

    def run(self, items, backup):
        """Move the given performers. Each is checked again first, so one whose tier or
        rating changed since the page was loaded is judged as it is now."""
        out = {"placed": [], "same": [], "kept": []}
        rows = self.mismatches(items)
        moving = {row["id"] for row in rows}
        out["same"] = [i for i in items if i not in moving]
        for tier in dict.fromkeys(row["tier"] for row in rows):
            part = Placer(self.stash, self.KIND, tier, move=True).run(
                [row["id"] for row in rows if row["tier"] == tier], backup)
            for key in ("placed", "same", "kept"):
                out[key] += part[key]
            if part.get("error"):
                out["error"] = part["error"]
                break
        return out


def battle_stats(performer):
    """HotOrNot's record for a performer: {battles, last}."""
    stats = (performer.get("custom_fields") or {}).get("hotornot_stats")
    try:
        stats = json.loads(stats) if isinstance(stats, str) else stats
        return {"battles": int(stats["total_matches"]), "last": stats.get("last_match") or ""}
    except (ValueError, TypeError, KeyError, AttributeError):
        return {"battles": 0, "last": ""}


def find_database(root=None):
    """Tier Maker's database next to this plugin, or one folder down."""
    root = root or HERE.parent
    name = f"{TIER_MAKER}/data/tier-maker.sqlite3"
    return next((p for p in [root / name, *sorted(root.glob("*/" + name))] if p.is_file()), None)


def back_up(source=None, folder=None, every=BACKUP_EVERY):
    """Copy Tier Maker's database, including changes still in its log. None when
    the latest copy is recent enough."""
    source = source or find_database()
    if source is None:
        raise TierMakerError("Could not find Tier Maker's data to back up. Nothing was changed.")
    folder = folder or HERE / "backups"
    folder.mkdir(exist_ok=True)
    copies = sorted(folder.glob("tier-maker-*.sqlite3"))
    if copies and time.time() - copies[-1].stat().st_mtime < every:
        return None
    target = folder / f"tier-maker-{datetime.now():%Y%m%d-%H%M%S-%f}.sqlite3"
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=12)) as src, \
                closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            # One self-contained file; Tier Maker switches it back when it opens it.
            dst.execute("PRAGMA journal_mode=DELETE")
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("the copy is damaged")
    except sqlite3.Error as exc:
        for leftover in folder.glob(target.name + "*"):
            leftover.unlink()
        raise TierMakerError(f"Could not back up Tier Maker's data ({exc}). Nothing was changed.") from exc
    for suffix in ("-wal", "-shm"):     # some SQLite builds leave an empty one behind
        target.with_name(target.name + suffix).unlink(missing_ok=True)
    for old in (copies + [target])[:-KEEP_BACKUPS]:
        old.unlink()
    return target


def main():
    payload = json.loads(sys.stdin.read())
    args = payload.get("args") or {}
    mode, items = args.get("mode"), [str(i) for i in args.get("ids") or []]
    try:
        stash = StashInterface(payload["server_connection"])
        if mode == "place":
            out = Placer(stash, args.get("kind"), args.get("tier"), args.get("move") is True).run(items, back_up)
        elif mode == "sync_preview":
            out = {"rows": Sync(stash).mismatches()}
        elif mode == "sync":
            out = Sync(stash).run(items, back_up)
        else:
            raise TierMakerError(f"Unknown operation: {mode}")
    except Exception as exc:
        log.error(str(exc))
        out = {"placed": [], "same": [], "kept": [], "rows": [], "error": str(exc)}
    print(json.dumps({"output": out}))


if __name__ == "__main__":
    main()
