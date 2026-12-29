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

class FakeStash:
    """Tier Maker's scene board in memory. Any other Stash call fails the test."""

    def __init__(self, placed=None, tiers="SAB"):
        self.placed = dict(placed or {})
        self.tiers = [{"id": f"id-{n}", "name": n} for n in tiers]
        self.rev = 5
        self.order = []
        self.before_set = lambda _item: None

    def call_GQL(self, query, variables=None):
        assert "runPluginOperation" in query, query
        assert variables["id"] == tt.TIER_MAKER
        try:
            return {"runPluginOperation": self.tier_maker(**variables["args"])}
        except ValueError as exc:
            return {"runPluginOperation": {"error": str(exc)}}

    def tier_maker(self, op, kind, item, **a):
        assert kind == "scenes"
        if op == "rankContext":
            return {"rev": self.rev, "tier": self.placed.get(item), "tiers": self.tiers}
        assert op == "setTier"
        self.before_set(item)
        if a["rev"] != self.rev:
            raise ValueError("The board changed. Check the current tier and try again.")
        self.placed[item] = a["tier"]
        self.order.append(item)
        self.rev += 1
        return {"rev": self.rev, "tier": a["tier"]}


def run(stash, items, move=False, backup=lambda: None):
    return tt.Placer(stash, "scenes", "id-B", move).run(items, backup)


class PlacementTests(unittest.TestCase):
    def test_places_in_the_order_selected(self):
        stash = FakeStash()
        self.assertEqual(run(stash, ["10", "9", "30"]), {"placed": ["10", "9", "30"], "same": [], "kept": []})
        self.assertEqual(stash.order, ["10", "9", "30"])

    def test_items_with_a_tier_are_left_alone_unless_moving(self):
        stash = FakeStash({"1": "id-S", "2": "id-B"})
        self.assertEqual(run(stash, ["1", "2"], backup=self.fail), {"placed": [], "same": ["2"], "kept": ["1"]})
        self.assertEqual(run(stash, ["1", "2"], move=True), {"placed": ["1"], "same": ["2"], "kept": []})
        self.assertEqual(stash.placed, {"1": "id-B", "2": "id-B"})

    def test_backs_up_once_before_the_first_change(self):
        stash, seen = FakeStash({"1": "id-B"}), []
        run(stash, ["1", "2", "3"], backup=lambda: seen.append(dict(stash.placed)))
        self.assertEqual(seen, [{"1": "id-B"}])

    def test_failed_backup_changes_nothing(self):
        def broken():
            raise tt.TierMakerError("disk full")
        stash = FakeStash()
        self.assertEqual(run(stash, ["1"], backup=broken)["error"], "disk full")
        self.assertEqual(stash.placed, {})

    def test_error_midway_reports_what_was_placed(self):
        stash = FakeStash()

        def fail_on_second(item):
            if item == "2":
                raise ValueError("Invalid library ID.")
        stash.before_set = fail_on_second
        self.assertEqual(run(stash, ["1", "2", "3"]),
                         {"placed": ["1"], "same": [], "kept": [], "error": "Invalid library ID."})

    def test_unknown_tier_and_board(self):
        self.assertIn("no longer exists", run(FakeStash(tiers="SA"), ["1"])["error"])
        with self.assertRaises(tt.TierMakerError):
            tt.Placer(FakeStash(), "images", "id-B")

    def test_missing_tier_maker(self):
        stash = FakeStash()
        with patch.object(stash, "tier_maker", return_value=None):
            self.assertIn("installed and enabled", run(stash, ["1"])["error"])


class ConcurrencyTests(unittest.TestCase):
    def changed_once(self, change):
        stash = FakeStash()

        def once(_item):
            stash.before_set = lambda _item: None
            stash.rev += 1
            change(stash)
        stash.before_set = once
        return stash

    def test_retries_after_an_unrelated_change(self):
        self.assertEqual(run(self.changed_once(lambda s: None), ["1", "2"])["placed"], ["1", "2"])

    def test_respects_a_tier_given_meanwhile(self):
        out = run(self.changed_once(lambda s: s.placed.update({"1": "id-S"})), ["1", "2"])
        self.assertEqual((out["placed"], out["kept"]), (["2"], ["1"]))

    def test_gives_up_when_the_board_keeps_changing(self):
        stash = FakeStash()

        def always(_item):
            stash.rev += 1
        stash.before_set = always
        self.assertIn("keeps changing", run(stash, ["1"])["error"])


class FakeLibrary(FakeStash):
    """Adds performers: {id: (tier name, rating, battles)}."""

    TIERS = [("S", 90), ("A", 80), ("B", 1)]

    def __init__(self, performers):
        super().__init__({i: f"id-{t}" for i, (t, _, _) in performers.items() if t})
        self.tiers = [{"id": f"id-{n}", "name": n, "low": low} for n, low in self.TIERS]
        self.performers = performers

    def call_GQL(self, query, variables=None):
        if "findPerformers" not in query:
            return super().call_GQL(query, variables)
        return {"findPerformers": {"performers": [
            {"id": i, "name": f"P{i}", "disambiguation": None, "rating100": rating,
             "custom_fields": {} if battles is None else
             {"hotornot_stats": '{"total_matches":%d,"last_match":"2026-12-28T10:00:00Z"}' % battles}}
            for i, (_, rating, battles) in self.performers.items() if i in variables["ids"]]}}

    def tier_maker(self, op, kind, **a):
        assert kind == "performers"
        if op == "library":
            assert a == {"view": "all", "snapshot": True}
            return {"snapshot": {"tiers": self.tiers, "rows": {
                t["id"]: [i for i, p in self.placed.items() if p == t["id"]] for t in self.tiers}}}
        return super().tier_maker(op, "scenes", **a)


class SyncTests(unittest.TestCase):
    def rows(self, performers):
        return [(r["id"], r["from"], r["to"], r["past"]) for r in tt.Sync(FakeLibrary(performers)).mismatches()]

    def test_lists_ratings_outside_the_tier_highest_first(self):
        self.assertEqual(self.rows({
            "1": ("S", 88, 9), "2": ("A", 93, 4), "3": ("S", 70, 3), "4": ("B", 85, 1)}),
            [("2", "A", "S", 4), ("1", "S", "A", 2), ("4", "B", "A", 6), ("3", "S", "B", 20)])

    def test_tier_edges_belong_to_the_tier(self):
        self.assertEqual(self.rows({"1": ("S", 100, 5), "2": ("S", 90, 5), "3": ("A", 89, 5), "4": ("A", 80, 5),
                                    "5": ("B", 79, 5), "6": ("B", 1, 5)}), [])

    def test_ignores_unrated_unranked_and_never_battled(self):
        self.assertEqual(self.rows({"1": ("S", None, 5), "2": (None, 50, 5), "3": ("S", 50, None), "4": ("S", 50, 0)}), [])

    def test_unreadable_stats_count_as_no_battles(self):
        for stats in (None, "nonsense", "[]", "{}", 5):
            self.assertEqual(tt.battle_stats({"custom_fields": {"hotornot_stats": stats}})["battles"], 0)

    def test_moves_only_the_given_performers_highest_rating_first(self):
        stash = FakeLibrary({"1": ("S", 82, 9), "2": ("S", 88, 9), "3": ("S", 50, 9), "4": ("S", 85, 9), "5": ("B", 95, 9)})
        out = tt.Sync(stash).run(["1", "2", "3", "5"], lambda: None)
        self.assertEqual(sorted(out["placed"]), ["1", "2", "3", "5"])
        self.assertEqual(stash.placed, {"1": "id-A", "2": "id-A", "3": "id-B", "4": "id-S", "5": "id-S"})
        self.assertEqual([i for i in stash.order if i in "12"], ["2", "1"])

    def test_someone_fixed_since_the_page_loaded_is_left_alone(self):
        stash = FakeLibrary({"1": ("A", 85, 9)})
        self.assertEqual(tt.Sync(stash).run(["1"], self.fail), {"placed": [], "same": ["1"], "kept": []})
        self.assertEqual(stash.order, [])

    def test_stops_at_the_first_error(self):
        def broken():
            raise tt.TierMakerError("disk full")
        stash = FakeLibrary({"1": ("S", 85, 9), "2": ("S", 50, 9)})
        self.assertEqual(tt.Sync(stash).run(["1", "2"], broken)["error"], "disk full")
        self.assertEqual(stash.order, [])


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
            copies = [tt.back_up(source, folder, every=0) for _ in range(tt.KEEP_BACKUPS + 2)]
        kept = sorted(folder.iterdir())
        self.assertEqual(kept, copies[2:])
        with closing(sqlite3.connect(kept[-1])) as db:
            self.assertEqual(db.execute("SELECT x FROM t").fetchall(), [(7,)])

            self.assertIsNone(tt.back_up(source, folder))   # the last one is recent
            self.assertEqual(len(list(folder.iterdir())), tt.KEEP_BACKUPS)

    def test_missing_database(self):
        with patch.object(tt, "find_database", return_value=None):
            with self.assertRaises(tt.TierMakerError):
                tt.back_up(folder=self.root)


if __name__ == "__main__":
    unittest.main()
