import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

# stashapi is only on the Stash server; the Stash API is faked below.
stashapi = types.ModuleType("stashapi")
stashapp = types.ModuleType("stashapi.stashapp")
stashapp.StashInterface = lambda _conn: object()
stash_log = types.ModuleType("stashapi.log")
for level in ("info", "debug", "error", "warning", "progress"):
    setattr(stash_log, level, lambda *_a, **_k: None)
stashapi.stashapp = stashapp
stashapi.log = stash_log
sys.modules.setdefault("stashapi", stashapi)
sys.modules.setdefault("stashapi.stashapp", stashapp)
sys.modules.setdefault("stashapi.log", stash_log)

PLUGIN_PATH = Path(__file__).resolve().parents[1] / "plugins" / "tierTagger" / "tierTagger.py"
SPEC = importlib.util.spec_from_file_location("tier_tagger", PLUGIN_PATH)
tt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tt)

FINDS = {find: kind for kind, (find, *_) in tt.KINDS.items()}
UPDATES = {row[3]: kind for kind, row in tt.KINDS.items()}


class FakeStash:
    """Stash and Tier Maker in memory. `items`: {kind: {id: {tag names}}}."""

    def __init__(self, items=None, placed=None, tags=("Tier S", "Tier A", "Tier B"), tiers="SAB"):
        self.tags = {name: str(i) for i, name in enumerate(tags, 100)}
        self.items = {k: {i: {self.tags[t] for t in names} for i, names in (items or {}).get(k, {}).items()}
                      for k in tt.KINDS}
        self.tiers = {k: [{"id": f"id-{n}", "name": n} for n in tiers] for k in tt.KINDS}
        self.placed = {k: dict((placed or {}).get(k, {})) for k in tt.KINDS}
        self.rev = dict.fromkeys(tt.KINDS, 5)
        self.writes = []
        self.before_set = None

    def call_GQL(self, query, variables=None):
        if "runPluginOperation" in query:
            try:
                return {"runPluginOperation": self.tier_maker(**variables["args"])}
            except ValueError as exc:
                return {"runPluginOperation": {"error": str(exc)}}
        if "findTags" in query:
            return {"findTags": {"tags": [{"id": i, "name": n} for n, i in self.tags.items()]}}
        if "tagCreate" in query:
            name = variables["input"]["name"]
            self.tags[name] = str(100 + len(self.tags))
            self.writes.append(("tag", name))
            return {"tagCreate": {"id": self.tags[name]}}
        for find, kind in FINDS.items():
            if find in query:
                wanted = set(variables["f"]["tags"]["value"])
                return {find: {kind: [{"id": i, "tags": [{"id": t} for t in sorted(tags)]}
                                      for i, tags in self.items[kind].items() if tags & wanted]}}
        for update, kind in UPDATES.items():
            if update in query:
                tag_ids = variables["input"]["tag_ids"]
                assert tag_ids["mode"] == "REMOVE"
                for i in variables["input"]["ids"]:
                    self.items[kind][i] -= set(tag_ids["ids"])
                self.writes.append(("untag", kind, list(variables["input"]["ids"])))
                return {update: []}
        raise AssertionError(query)

    def tier_maker(self, op, kind, **a):
        placed, names = self.placed[kind], {t["id"]: t["name"] for t in self.tiers[kind]}
        if op == "rankContext":
            tier = next((t for t, n in names.items() if n == placed.get(a["item"])), None)
            return {"rev": self.rev[kind], "tier": tier, "tiers": self.tiers[kind]}
        if op == "cardTiers":
            assert 1 <= len(a["ids"]) <= 500
            return {"tiers": [{"name": n, "ids": ids} for n in names.values()
                              if (ids := [i for i in a["ids"] if placed.get(i) == n])]}
        assert op == "setTier"
        if self.before_set:
            self.before_set(kind, a["item"])
        if a["rev"] != self.rev[kind]:
            raise ValueError("The board changed. Check the current tier and try again.")
        placed[a["item"]] = names[a["tier"]]
        self.rev[kind] += 1
        self.writes.append(("place", kind, a["item"], names[a["tier"]]))
        return {"rev": self.rev[kind], "tier": a["tier"]}


def run(stash, write=True, move=False, backup=lambda: "x"):
    return tt.Tagger(stash, move).run(write, backup)


class PlacementTests(unittest.TestCase):
    def test_places_on_every_board_and_removes_only_the_tier_tag(self):
        stash = FakeStash({"scenes": {"10": ["Tier B", "Other"], "9": ["Tier B"]},
                           "performers": {"1": ["Tier S"]}, "studios": {"2": ["Tier A"]}},
                          tags=("Tier S", "Tier A", "Tier B", "Other"))
        self.assertEqual(run(stash), 4)
        self.assertEqual(stash.placed, {"scenes": {"9": "B", "10": "B"}, "performers": {"1": "S"},
                                        "studios": {"2": "A"}})
        self.assertEqual(stash.items["scenes"], {"10": {stash.tags["Other"]}, "9": set()})
        self.assertEqual([w[2] for w in stash.writes if w[:2] == ("place", "scenes")], ["9", "10"])

    def test_preview_writes_nothing(self):
        stash = FakeStash({"scenes": {"1": ["Tier B"], "2": ["Tier A"]}}, {"scenes": {"2": "A"}})
        self.assertEqual(run(stash, write=False, backup=self.fail), 1)
        self.assertEqual(stash.writes, [])

    def test_item_in_another_tier_is_left_with_its_tag(self):
        stash = FakeStash({"scenes": {"1": ["Tier B"]}}, {"scenes": {"1": "S"}})
        self.assertEqual(run(stash), 0)
        self.assertEqual((stash.placed["scenes"], stash.writes), ({"1": "S"}, []))

    def test_move_existing(self):
        stash = FakeStash({"scenes": {"1": ["Tier B"]}}, {"scenes": {"1": "S"}})
        self.assertEqual(run(stash, move=True), 1)
        self.assertEqual((stash.placed["scenes"], stash.items["scenes"]), ({"1": "B"}, {"1": set()}))

    def test_item_already_in_the_tier_only_loses_its_tag(self):
        stash = FakeStash({"scenes": {"1": ["Tier B"]}}, {"scenes": {"1": "B"}})
        self.assertEqual(run(stash, move=True), 0)
        self.assertEqual(stash.writes, [("untag", "scenes", ["1"])])

    def test_two_tier_tags_are_skipped(self):
        stash = FakeStash({"scenes": {"1": ["Tier B", "Tier A"]}})
        self.assertEqual(run(stash), 0)
        self.assertEqual(stash.writes, [])

    def test_unknown_and_duplicate_tier_names_are_skipped(self):
        stash = FakeStash({"scenes": {"1": ["Tier Z"], "2": ["Tier B"]}}, tags=("Tier Z", "Tier B"), tiers="ABB")
        self.assertEqual(run(stash), 0)
        self.assertEqual(stash.writes, [])

    def test_tag_match_ignores_case(self):
        stash = FakeStash({"scenes": {"1": ["tier b"]}}, tags=("tier b",))
        self.assertEqual(run(stash), 1)

    def test_backup_comes_first_and_its_failure_stops_the_run(self):
        stash = FakeStash({"scenes": {"1": ["Tier B"], "2": ["Tier A"]}}, {"scenes": {"2": "A"}})

        def broken():
            raise tt.TierMakerError("disk full")
        with self.assertRaises(tt.TierMakerError):
            run(stash, backup=broken)
        self.assertEqual(stash.writes, [])


class ConcurrencyTests(unittest.TestCase):
    def stash(self, change):
        stash = FakeStash({"scenes": {"1": ["Tier B"], "2": ["Tier B"]}})

        def once(kind, _item):
            stash.before_set = None
            stash.rev[kind] += 1
            change(stash)
        stash.before_set = once
        return stash

    def test_retries_after_an_unrelated_change(self):
        stash = self.stash(lambda s: None)
        self.assertEqual(run(stash), 2)
        self.assertEqual(stash.items["scenes"], {"1": set(), "2": set()})

    def test_respects_a_tier_given_during_the_run(self):
        stash = self.stash(lambda s: s.placed["scenes"].update({"1": "S"}))
        self.assertEqual(run(stash), 1)
        self.assertEqual(stash.placed["scenes"], {"1": "S", "2": "B"})
        self.assertEqual(stash.items["scenes"]["1"], {stash.tags["Tier B"]})

    def test_stops_when_the_tier_is_removed_during_the_run(self):
        stash = self.stash(lambda s: s.tiers["scenes"].pop())
        with self.assertRaises(tt.TierMakerError):
            run(stash)
        self.assertEqual(stash.placed["scenes"], {})

    def test_failure_midway_untags_what_was_placed(self):
        stash = FakeStash({"scenes": {"1": ["Tier B"], "2": ["Tier B"]}})

        def fail_on_second(_kind, item):
            if item == "2":
                raise ValueError("Invalid library ID.")
        stash.before_set = fail_on_second
        with self.assertRaises(tt.TierMakerError):
            run(stash)
        self.assertEqual(stash.items["scenes"], {"1": set(), "2": {stash.tags["Tier B"]}})


class TagTests(unittest.TestCase):
    def test_creates_only_missing_tags_once(self):
        stash = FakeStash(tags=("tier s",))
        self.assertEqual(tt.Tagger(stash).create_tags(), 2)
        self.assertEqual(stash.writes, [("tag", "Tier A"), ("tag", "Tier B")])
        self.assertEqual(tt.Tagger(stash).create_tags(), 0)

    def test_missing_tier_maker_is_an_error(self):
        stash = FakeStash()
        with patch.object(stash, "tier_maker", return_value=None):
            with self.assertRaises(tt.TierMakerError):
                tt.Tagger(stash).create_tags()


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_copy_includes_the_write_ahead_log_and_old_copies_go(self):
        source = self.root / "stash-tier-maker/data/tier-maker.sqlite3"
        source.parent.mkdir(parents=True)
        folder = self.root / "backups"
        with closing(sqlite3.connect(source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE t(x)")
            db.execute("INSERT INTO t VALUES(7)")
            db.commit()
            self.assertEqual(tt.find_database(self.root), source)
            copies = [tt.back_up(source, folder) for _ in range(tt.KEEP_BACKUPS + 2)]
        kept = sorted(folder.iterdir())
        self.assertEqual(kept, copies[2:])
        with closing(sqlite3.connect(kept[-1])) as db:
            self.assertEqual(db.execute("SELECT x FROM t").fetchall(), [(7,)])

    def test_missing_database(self):
        with patch.object(tt, "find_database", return_value=None):
            with self.assertRaises(tt.TierMakerError):
                tt.back_up(folder=self.root)


if __name__ == "__main__":
    unittest.main()
