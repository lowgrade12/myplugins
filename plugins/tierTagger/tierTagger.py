"""Tier Tagger: bulk placement for Tier Maker, driven by tags.

Every change goes through Tier Maker's own "setTier" operation, the one its tier
picker uses on detail pages, so its database is never written from here. The only
direct access to that file is a read-only copy, taken as a backup before a run.
"""
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

import stashapi.log as log
from stashapi.stashapp import StashInterface

PLUGIN_ID = "tierTagger"
TIER_MAKER = "stash-tier-maker"
PREFIX = "Tier "
CHUNK = 100          # items placed before their tags are removed
LOOKUP = 500         # Tier Maker's limit for one cardTiers request
KEEP_BACKUPS = 10
STALE = "The board changed"

HERE = Path(__file__).resolve().parent
# board: (find query, filter argument, filter type, bulk update)
KINDS = {
    "scenes": ("findScenes", "scene_filter", "SceneFilterType", "bulkSceneUpdate", "BulkSceneUpdateInput"),
    "performers": ("findPerformers", "performer_filter", "PerformerFilterType",
                   "bulkPerformerUpdate", "BulkPerformerUpdateInput"),
    "studios": ("findStudios", "studio_filter", "StudioFilterType", "bulkStudioUpdate", "BulkStudioUpdateInput"),
}


class TierMakerError(Exception):
    pass


def tag_key(tier_name):
    return (PREFIX + tier_name).casefold()


def chunks(rows, size):
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def count(number, kind):
    return f"{number} {kind if number != 1 else kind[:-1]}"


class Tagger:
    def __init__(self, stash, move_existing=False):
        self.stash = stash
        self.move_existing = move_existing

    # --- Stash -----------------------------------------------------------

    def tier_maker(self, op, kind, **args):
        reply = self.stash.call_GQL(
            "mutation($id: ID!, $args: Map!) { runPluginOperation(plugin_id: $id, args: $args) }",
            {"id": TIER_MAKER, "args": {"op": op, "kind": kind, **args}},
        )
        result = (reply or {}).get("runPluginOperation")
        if isinstance(result, str):
            result = json.loads(result)
        if not isinstance(result, dict):
            raise TierMakerError("Tier Maker did not answer. Is it installed and enabled?")
        if result.get("error"):
            raise TierMakerError(result["error"])
        return result

    def tier_tags(self):
        """{casefolded name: tag} for every tag that starts with the prefix."""
        reply = self.stash.call_GQL(
            "query($f: TagFilterType) { findTags(tag_filter: $f, filter: {per_page: -1}) { tags { id name } } }",
            {"f": {"name": {"value": PREFIX.strip(), "modifier": "INCLUDES"}}},
        )
        return {t["name"].casefold(): t for t in reply["findTags"]["tags"]
                if t["name"].casefold().startswith(PREFIX.casefold())}

    def tagged(self, kind, tag_ids):
        """[(item id, its tier tag ids)], in ID order."""
        find, arg, filter_type, _, _ = KINDS[kind]
        reply = self.stash.call_GQL(
            f"query($f: {filter_type}) {{ {find}({arg}: $f, filter: {{per_page: -1}}) "
            f"{{ {kind} {{ id tags {{ id }} }} }} }}",
            {"f": {"tags": {"value": tag_ids, "modifier": "INCLUDES", "depth": 0}}},
        )
        wanted = set(tag_ids)
        rows = [(str(r["id"]), [t["id"] for t in r["tags"] if t["id"] in wanted]) for r in reply[find][kind]]
        return sorted(rows, key=lambda row: int(row[0]))

    def untag(self, kind, items, tag_id):
        if not items:
            return
        update, input_type = KINDS[kind][3:]
        self.stash.call_GQL(
            f"mutation($input: {input_type}!) {{ {update}(input: $input) {{ id }} }}",
            {"input": {"ids": items, "tag_ids": {"ids": [tag_id], "mode": "REMOVE"}}},
        )

    # --- Planning --------------------------------------------------------

    def current_tiers(self, kind, items):
        """{item id: tier name} for the items that already have a tier."""
        out = {}
        for part in chunks(items, LOOKUP):
            for tier in self.tier_maker("cardTiers", kind, ids=part)["tiers"]:
                out.update((str(i), tier["name"]) for i in tier["ids"])
        return out

    def plan(self, kind, tags):
        """What to do on one board, or None when nothing there has a tier tag."""
        rows = self.tagged(kind, [t["id"] for t in tags.values()]) if tags else []
        if not rows:
            return None
        board = self.tier_maker("rankContext", kind, item=rows[0][0], includeLists=True)
        by_key = {}
        for tier in board["tiers"]:
            by_key.setdefault(tag_key(tier["name"]), []).append(tier)
        targets = {}     # tag id -> tier
        for key, tag in tags.items():
            matches = by_key.get(key, [])
            if len(matches) == 1:
                targets[tag["id"]] = matches[0]
            elif any(tag["id"] in ids for _, ids in rows):
                log.warning(f'[{kind}] ignoring "{tag["name"]}": '
                            + ("several tiers have that name" if matches else "no tier has that name"))
        current = self.current_tiers(kind, [i for i, _ in rows])
        steps = {}       # tag id -> {place, done, kept}
        conflicts = []
        for item, ids in rows:
            ids = [i for i in ids if i in targets]
            if len(ids) > 1:
                conflicts.append(item)
            if len(ids) != 1:
                continue
            step = steps.setdefault(ids[0], {"place": [], "done": [], "kept": []})
            tier = current.get(item)
            if tier == targets[ids[0]]["name"]:
                step["done"].append(item)
            elif tier and not self.move_existing:
                step["kept"].append(item)
            else:
                step["place"].append(item)
        if conflicts:
            log.warning(f"[{kind}] skipping {len(conflicts)} with more than one tier tag: IDs {listing(conflicts)}")
        return {"rev": board["rev"], "targets": targets, "steps": steps}

    # --- Tasks -----------------------------------------------------------

    def create_tags(self):
        existing = self.tier_tags()
        created = 0
        for kind in KINDS:
            for tier in self.tier_maker("rankContext", kind, item="1", includeLists=True)["tiers"]:
                key = tag_key(tier["name"])
                if key in existing:
                    continue
                name = PREFIX + tier["name"]
                # Auto Tag would otherwise match these names in file paths.
                self.stash.call_GQL(
                    "mutation($input: TagCreateInput!) { tagCreate(input: $input) { id } }",
                    {"input": {"name": name, "ignore_auto_tag": True,
                               "description": "Used by Tier Tagger to place items in Tier Maker."}},
                )
                existing[key] = {"name": name}
                created += 1
                log.info(f'Created tag "{name}"')
        log.info(f"Created {count(created, 'tags')}.")
        return created

    def run(self, write, backup=None):
        tags = self.tier_tags()
        if not tags:
            log.info('No tier tags found. Run "Create tier tags" first.')
            return 0
        plans = {}
        for kind in KINDS:
            plan = self.plan(kind, tags)
            if plan and plan["steps"]:
                plans[kind] = plan
        names = {t["id"]: t["name"] for t in tags.values()}
        for kind, plan in plans.items():
            for tag_id, step in plan["steps"].items():
                tier = plan["targets"][tag_id]["name"]
                if step["place"]:
                    log.info(f"[{kind}] {len(step['place'])} to place in {tier}")
                if step["done"]:
                    log.info(f"[{kind}] {len(step['done'])} already in {tier}; only the tag goes")
                if step["kept"]:
                    log.warning(f'[{kind}] {len(step["kept"])} tagged "{names[tag_id]}" already in another tier, '
                                f"left alone: IDs {listing(step['kept'])}")
        total = sum(len(s["place"]) for p in plans.values() for s in p["steps"].values())
        if not write:
            log.info(f"Preview only: {count(total, 'items')} would be placed. Nothing was changed.")
            return total
        if total and backup:
            log.info(f"Backed up Tier Maker's data to {backup()}")
        placed = 0
        for kind, plan in plans.items():
            rev = plan["rev"]
            for tag_id, step in plan["steps"].items():
                self.untag_all(kind, step["done"], tag_id)
                for part in chunks(step["place"], CHUNK):
                    done = []
                    try:
                        for item in part:
                            rev, ok = self.place(kind, item, plan["targets"][tag_id], rev)
                            if ok:
                                done.append(item)
                                placed += 1
                                log.progress(placed / total)
                    finally:
                        # Also after a failure: what was placed no longer needs its tag.
                        self.untag(kind, done, tag_id)
        log.info(f"Placed {count(placed, 'items')} in Tier Maker.")
        return placed

    def untag_all(self, kind, items, tag_id):
        for part in chunks(items, CHUNK):
            self.untag(kind, part, tag_id)

    def place(self, kind, item, tier, rev):
        """(new revision, placed). Reads the board again if it changed meanwhile."""
        for _ in range(5):
            try:
                return self.tier_maker("setTier", kind, item=item, tier=tier["id"], rev=rev)["rev"], True
            except TierMakerError as exc:
                if not str(exc).startswith(STALE):
                    raise
            board = self.tier_maker("rankContext", kind, item=item, includeLists=True)
            rev = board["rev"]
            now = next((t for t in board["tiers"] if t["id"] == tier["id"]), None)
            if now is None or now["name"] != tier["name"]:
                raise TierMakerError(f"The {tier['name']} tier was edited during the run. Run the task again.")
            if board["tier"] and board["tier"] != tier["id"] and not self.move_existing:
                log.warning(f"[{kind}] {item} was given another tier during the run; left alone")
                return rev, False
        raise TierMakerError("Tier Maker's board keeps changing. Close it and run the task again.")


def listing(items, limit=20):
    more = len(items) - limit
    return ", ".join(items[:limit]) + (f" and {more} more" if more > 0 else "")


def find_database(root=None):
    """Tier Maker's database next to this plugin, or one folder down."""
    root = root or HERE.parent
    name = f"{TIER_MAKER}/data/tier-maker.sqlite3"
    return next((p for p in [root / name, *sorted(root.glob("*/" + name))] if p.is_file()), None)


def back_up(source=None, folder=None):
    """Copy Tier Maker's database, including changes still in its log."""
    source = source or find_database()
    if source is None:
        raise TierMakerError("Could not find Tier Maker's data to back up. Nothing was changed.")
    folder = folder or HERE / "backups"
    folder.mkdir(exist_ok=True)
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
    for old in sorted(folder.glob("tier-maker-*.sqlite3"))[:-KEEP_BACKUPS]:
        old.unlink()
    return target


def main():
    payload = json.loads(sys.stdin.read())
    mode = (payload.get("args") or {}).get("mode")
    stash = StashInterface(payload["server_connection"])
    try:
        config = stash.call_GQL("query { configuration { plugins } }")["configuration"]["plugins"] or {}
        tagger = Tagger(stash, bool((config.get(PLUGIN_ID) or {}).get("moveExisting")))
        if mode == "create_tags":
            tagger.create_tags()
        elif mode in ("preview", "place"):
            tagger.run(write=mode == "place", backup=back_up)
        else:
            raise TierMakerError(f"Unknown task: {mode}")
    except Exception as exc:
        log.error(str(exc))
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps({"output": "ok"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
