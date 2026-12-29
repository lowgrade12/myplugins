"""Tier Tagger: bulk placement for Tier Maker.

tierTagger.js calls this with the cards selected in a Stash list, or from the page
that moves performers whose rating left their tier. Every change goes through Tier
Maker's own operations, "setTier" and "placeAt", the ones its detail pages use.
Nothing in Stash is edited, so no other plugin's update hooks run, and Tier Maker's
database is only read, to back it up.
"""
import json
import sqlite3
import sys
import time
from bisect import bisect_right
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
ORDER_CHUNK = 50     # moves per call, so the page can show progress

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
    """Performers whose rating no longer fits their tier, after HotOrNot battles or
    after the tier's own cutoffs were changed."""

    KIND = "performers"

    def __init__(self, stash):
        self.stash = stash
        self.placer = Placer(stash, self.KIND, None)
        self.load()

    def load(self):
        # A plain read of the whole board, the one Tier Maker's own page starts with.
        board = self.placer.tier_maker("library", view="all", snapshot=True)["snapshot"]
        self.rev, self.ranges, high = board["rev"], {}, 100
        for tier in board["tiers"]:      # from the top down
            self.ranges[tier["id"]] = (tier, tier["low"], high)
            high = tier["low"] - 1
        self.rows = {tier: [str(i) for i in ids] for tier, ids in board["rows"].items()}
        placed = [i for ids in self.rows.values() for i in ids]
        self.performers = {} if not placed else {str(p["id"]): p for p in self.stash.call_GQL(
            "query($ids: [ID!]) { findPerformers(ids: $ids, filter: {per_page: -1}) "
            "{ performers { id name disambiguation rating100 custom_fields } } }",
            {"ids": placed})["findPerformers"]["performers"]}

    def rating(self, item):
        return (self.performers.get(item) or {}).get("rating100")

    def fits(self, item, tier):
        _, low, high = self.ranges[tier]
        return low <= (self.rating(item) or 0) <= high

    def mismatch(self, item):
        """The performer's row for the page, or None when they fit or have no tier or rating."""
        rating, at = self.rating(item), next((t for t, ids in self.rows.items() if item in ids), None)
        if not rating or at is None or self.fits(item, at):
            return None
        performer, (tier, low, high) = self.performers[item], self.ranges[at]
        target = next((t for t, lowest, _ in self.ranges.values() if rating >= lowest), None)
        if target is None:      # below the lowest tier's cutoff
            return None
        return {"id": item, "name": performer["name"], "disambiguation": performer["disambiguation"] or "",
                "from": tier["name"], "to": target["name"], "tier": target["id"], "rating": rating,
                "past": low - rating if rating < low else rating - high, **battle_stats(performer)}

    def mismatches(self):
        """[{id, name, disambiguation, from, to, tier, rating, past, battles, last}],
        highest rating first. `past` is how many points the rating is outside the tier."""
        rows = [row for ids in self.rows.values() for i in ids if (row := self.mismatch(i))]
        return sorted(rows, key=lambda row: (-row["rating"], int(row["id"])))

    def anchor(self, item, tier):
        """Who to place the performer directly above to follow the ratings, None for the
        bottom. The order may have been changed by hand, so this is the spot with the fewest
        neighbors on the wrong side. Those who don't fit the tier themselves don't count."""
        rating = self.rating(item)
        ids = [i for i in self.rows[tier] if i != item and self.fits(i, tier)]
        wrong = best = sum(self.rating(i) > rating for i in ids)      # at the very top
        at = 0
        for index, other in enumerate(ids, 1):
            wrong += (self.rating(other) < rating) - (self.rating(other) > rating)
            if wrong <= best:       # on a tie the lower spot, below equal ratings
                best, at = wrong, index
        return ids[at] if at < len(ids) else None

    def moved(self, item, tier, anchor, rev):
        """Follow a move here instead of reading the whole board again."""
        self.rev = rev
        for ids in self.rows.values():
            if item in ids:
                ids.remove(item)
        ids = self.rows[tier]
        ids.insert(len(ids) if anchor is None else ids.index(anchor), item)

    def disordered(self, tier):
        """(settled, others): the most members already in rating order, highest first,
        and those who have to move for the tier to follow the ratings. Unrated
        performers are in neither."""
        ids = [i for i in self.rows[tier] if self.rating(i)]
        # Longest non-increasing run of ratings: `ends` holds, per length, the best last
        # value so far (negated, so ascending) and `last` its index in `ids`.
        ends, last, before = [], [], []
        for index, item in enumerate(ids):
            value = -self.rating(item)
            at = bisect_right(ends, value)
            before.append(last[at - 1] if at else None)
            ends[at:at + 1], last[at:at + 1] = [value], [index]
        keep, index = set(), last[-1] if last else None
        while index is not None:
            keep.add(index)
            index = before[index]
        return ([i for n, i in enumerate(ids) if n in keep], [i for n, i in enumerate(ids) if n not in keep])

    def out_of_order(self):
        return sum(len(self.disordered(tier)[1]) for tier in self.rows)

    def order(self, limit, backup):
        """Move up to `limit` performers within their tier so it follows the ratings.
        {moved, left[, error]}; every move leaves at least one fewer to go."""
        out, stale, backed_up = {"moved": 0}, 0, False
        try:
            while out["moved"] < limit:
                tier, settled, others = next(
                    ((t, *found) for t in self.rows if (found := self.disordered(t))[1]), (None, [], []))
                if not others:
                    break
                item = others[0]
                anchor = next((i for i in settled if self.rating(i) < self.rating(item)), None)
                if not backed_up:
                    backup()
                    backed_up = True
                try:
                    reply = self.placer.tier_maker("placeAt", item=item, tier=tier, anchor=anchor, rev=self.rev)
                except TierMakerError as exc:
                    stale += 1
                    if not str(exc).startswith(STALE):
                        raise
                    if stale == 5:
                        raise TierMakerError("Tier Maker's board keeps changing. Close it and try again.") from exc
                    self.load()
                    continue
                stale = 0
                self.moved(item, tier, anchor, reply["rev"])
                out["moved"] += 1
        except Exception as exc:
            log.error(str(exc))
            out["error"] = str(exc)
        return {**out, "left": self.out_of_order()}

    def run(self, items, backup):
        """Move the given performers. Each is checked against the board as it is now, so
        one whose tier or rating changed since the page was loaded is judged afresh."""
        out = {"placed": [], "same": [], "kept": []}
        backed_up = False
        try:
            for item in sorted(items, key=lambda i: -(self.rating(i) or 0)):
                for _ in range(5):
                    row = self.mismatch(item)
                    if not row:
                        out["same"].append(item)
                        break
                    if not backed_up:
                        backup()
                        backed_up = True
                    anchor = self.anchor(item, row["tier"])
                    try:
                        reply = self.placer.tier_maker("placeAt", item=item, tier=row["tier"],
                                                       anchor=anchor, rev=self.rev)
                    except TierMakerError as exc:
                        if not str(exc).startswith(STALE):
                            raise
                        self.load()
                        continue
                    self.moved(item, row["tier"], anchor, reply["rev"])
                    out["placed"].append(item)
                    break
                else:
                    raise TierMakerError("Tier Maker's board keeps changing. Close it and try again.")
        except Exception as exc:
            log.error(str(exc))
            out["error"] = str(exc)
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
            sync = Sync(stash)
            out = {"rows": sync.mismatches(), "disordered": sync.out_of_order()}
        elif mode == "sync":
            out = Sync(stash).run(items, back_up)
        elif mode == "order":
            out = Sync(stash).order(ORDER_CHUNK, back_up)
        else:
            raise TierMakerError(f"Unknown operation: {mode}")
    except Exception as exc:
        log.error(str(exc))
        out = {"placed": [], "same": [], "kept": [], "rows": [], "error": str(exc)}
    print(json.dumps({"output": out}))


if __name__ == "__main__":
    main()
