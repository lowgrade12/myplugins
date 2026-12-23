import json
import random
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
RESTASH_DIR = REPO_ROOT / "plugins" / "restash"
sys.path.insert(0, str(RESTASH_DIR))

try:   # real stashapp-tools if installed, else a no-op stand-in
    import stashapi.log  # noqa: F401
    import stashapi.stashapp  # noqa: F401
except ImportError:
    _log = types.ModuleType("stashapi.log")
    for _name in ("info", "debug", "warning", "error", "progress"):
        setattr(_log, _name, lambda *a, **k: None)
    _stashapp = types.ModuleType("stashapi.stashapp")
    _stashapp.StashInterface = object
    _pkg = types.ModuleType("stashapi")
    _pkg.log, _pkg.stashapp = _log, _stashapp
    sys.modules.update({"stashapi": _pkg, "stashapi.log": _log,
                        "stashapi.stashapp": _stashapp})

import algorithm  # noqa: E402
import config  # noqa: E402
import models  # noqa: E402
import rating_model  # noqa: E402
import ratings_backup  # noqa: E402
import restash  # noqa: E402
import state  # noqa: E402
import stash_io  # noqa: E402
import tier_maker  # noqa: E402
import writer  # noqa: E402


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeStash:
    """In-memory Stash answering the GraphQL calls Restash makes."""

    def __init__(self, n_scenes=60, n_performers=10, seed=7):
        rng = random.Random(seed)
        now = datetime.now(timezone.utc)
        self.performers = {
            str(i): {"id": str(i), "name": f"P{i}", "favorite": i == 1,
                     "rating100": None, "o_counter": 0, "scene_count": 0,
                     "created_at": _iso(now - timedelta(days=400)), "tags": [],
                     "custom_fields": {}}
            for i in range(1, n_performers + 1)}
        self.scenes = {}
        for i in range(1, n_scenes + 1):
            self.add_scene(str(i), rng, now, watched=rng.random() < 0.4)
        self.plugins = {"restash": True, "other_a": True, "other_b": True,
                        "already_off": False}
        self.exclude_tag_id = None
        self.calls = []

    def add_performer(self, pid, favorite=False, tag_ids=(), gender=None):
        self.performers[pid] = {
            "id": pid, "name": f"P{pid}", "gender": gender,
            "favorite": favorite, "rating100": None,
            "o_counter": 0, "scene_count": 0,
            "created_at": _iso(datetime.now(timezone.utc)),
            "tags": [{"id": t} for t in tag_ids], "custom_fields": {}}
        return self.performers[pid]

    def add_scene(self, sid, rng, now, watched=False):
        plays = ([_iso(now - timedelta(days=rng.randint(1, 300)))
                  for _ in range(rng.randint(1, 4))] if watched else [])
        os_ = plays[:1] if watched and rng.random() < 0.5 else []
        self.scenes[sid] = {
            "id": sid, "title": f"S{sid}", "organized": False, "rating100": None,
            "date": None, "created_at": _iso(now - timedelta(days=rng.randint(1, 500))),
            "resume_time": 0.0, "play_duration": 1500.0 * len(plays),
            "play_count": len(plays), "o_counter": len(os_),
            "last_played_at": max(plays) if plays else None,
            "play_history": plays, "o_history": os_,
            "files": [{"duration": 1800.0, "height": 1080}],
            "tags": [{"id": str(rng.randint(1, 8))}],
            "performers": [{"id": str(rng.randint(1, len(self.performers)))}],
            "studio": {"id": str(rng.randint(1, 3))}, "scene_markers": [],
            "custom_fields": {}}
        return self.scenes[sid]

    def mutations(self):
        return [c for c in self.calls if c[0].lstrip().startswith("mutation(")]

    def call_GQL(self, query, variables=None):
        variables = variables or {}
        self.calls.append((query, variables))
        if "__type" in query:
            name = "custom_fields" if "SceneUpdateInput" in query else "remove"
            return {"__type": {"inputFields": [{"name": name}]}}
        if "configuration" in query:
            return {"configuration": {"plugins": {}}}
        if "setPluginsEnabled" in query:
            self.plugins.update(variables["enabledMap"])
            return {"setPluginsEnabled": True}
        if "plugins" in query:
            return {"plugins": [{"id": k, "enabled": v} for k, v in self.plugins.items()]}
        if "findTags" in query:
            q = variables["filter"]["q"]
            tags = [{"id": self.exclude_tag_id, "name": q}] if self.exclude_tag_id else []
            return {"findTags": {"tags": tags}}
        if "findScene(" in query:
            return {"findScene": self.scenes.get(variables["id"])}
        if "findPerformer(" in query:
            return {"findPerformer": self.performers.get(variables["id"])}
        if "findScenes" in query or "findPerformers" in query:
            root, sub, store = (("findScenes", "scenes", self.scenes)
                                if "findScenes" in query
                                else ("findPerformers", "performers", self.performers))
            f = variables["filter"]
            items = sorted(store.values(), key=lambda x: int(x["id"]))
            perf_filter = (variables.get("scene_filter") or {}).get("performers")
            if perf_filter:
                wanted = set(perf_filter["value"])
                items = [x for x in items
                         if wanted & {p["id"] for p in x["performers"]}]
            start = (f["page"] - 1) * f["per_page"]
            return {root: {sub: items[start:start + f["per_page"]]}}
        if query.lstrip().startswith("mutation("):
            store = self.scenes if "sceneUpdate" in query else self.performers
            out = {}
            for k, inp in variables.items():
                ent = store[inp["id"]]
                cf = inp.get("custom_fields") or {}
                ent["custom_fields"].update(cf.get("partial") or {})
                for key in cf.get("remove") or []:
                    ent["custom_fields"].pop(key, None)
                if "rating100" in inp:
                    ent["rating100"] = inp["rating100"]
                out["u" + k[1:]] = {"id": inp["id"]}
            return out
        raise AssertionError(f"unexpected query: {query[:80]}")


class TempPathsMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.state_path = str(tmp / "restash_state.json")
        self.disabled_path = tmp / ".restash_disabled_plugins.json"
        self.tier_db = None
        patches = [
            mock.patch.object(state, "default_state_path", lambda: self.state_path),
            mock.patch.object(restash, "_disabled_plugins_path", lambda: self.disabled_path),
            mock.patch.object(ratings_backup, "default_backup_path",
                              lambda: str(tmp / "restash_ratings_backup.json")),
            mock.patch.object(ratings_backup, "default_mirrored_path",
                              lambda: str(tmp / "restash_mirrored_performers.json")),
            mock.patch.object(tier_maker, "find_database", lambda *a: self.tier_db),
            mock.patch.object(restash, "PLUGIN_ID", "restash"),
            mock.patch.object(restash, "_dry_run_report_path",
                              lambda: tmp / "restash_dry_run.txt"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def run_task(self, stash, mode):
        with mock.patch.object(stash_io, "connect", lambda conn: stash):
            return restash.run({"args": {"mode": mode}, "server_connection": {}})

    def run_hook(self, stash, scene_id, hook_type="Scene.Create.Post"):
        with mock.patch.object(stash_io, "connect", lambda conn: stash):
            return restash.run({"server_connection": {},
                                "args": {"hookContext": {"type": hook_type,
                                                         "id": scene_id}}})


class WriteHysteresisTest(unittest.TestCase):
    def partial(self, score, wildcard=False):
        comps = {"base": 0.1}
        if wildcard:
            comps["wildcard"] = 1.0
        return {"restash_score": score, "restash_components": json.dumps(comps)}

    def test_threshold(self):
        self.assertTrue(writer.needs_write({}, self.partial(50), 3))
        self.assertFalse(writer.needs_write({"restash_score": "50"}, self.partial(50), 3))
        self.assertFalse(writer.needs_write({"restash_score": 50}, self.partial(52), 3))
        self.assertTrue(writer.needs_write({"restash_score": 50}, self.partial(53), 3))
        self.assertTrue(writer.needs_write({"restash_score": 50}, self.partial(51), 1))

    def test_wildcard_changes_always_write(self):
        old_wild = {"restash_score": 90, **{k: v for k, v in
                    self.partial(90, wildcard=True).items() if k != "restash_score"}}
        self.assertTrue(writer.needs_write(old_wild, self.partial(89), 3))
        self.assertTrue(writer.needs_write({"restash_score": 88},
                                           self.partial(89, wildcard=True), 3))

    def test_mirror_follows_stored_score(self):
        cfg = config.Settings(mirror_to_rating100=True)
        score = algorithm.models.SceneScore("1", 0.1, 52, 0.52, 0, False, {})
        stash = mock.Mock()
        stats = writer.write_scores(stash, "scene", {"1": score},
                                    {"1": {"restash_score": 50}}, cfg, "now",
                                    current_ratings={"1": 50})
        self.assertEqual(stats["would_write"], 0)
        stats = writer.write_scores(stash, "scene", {"1": score},
                                    {"1": {"restash_score": 50}}, cfg, "now",
                                    current_ratings={"1": 77})
        self.assertEqual(stats["would_write"], 1)


class JitterAndQuantileTest(unittest.TestCase):
    def test_jitter_seed_holds_within_period(self):
        cfg = config.Settings(jitter_period_days=7)
        day0 = datetime(2026, 1, 1, tzinfo=timezone.utc)   # epoch day 20454 = 7 * 2922
        seeds = [algorithm.jitter_seed(day0 + timedelta(days=d, hours=13), "x", cfg)
                 for d in range(8)]
        self.assertEqual(len(set(seeds[:7])), 1)
        self.assertNotEqual(seeds[6], seeds[7])
        daily = config.Settings(jitter_period_days=1)
        self.assertEqual(algorithm.jitter_seed(day0, "2026-01-01", daily), "2026-01-01")

    def test_percentile_from_quantiles(self):
        values = [float(i) for i in range(1000)]
        q = algorithm.raw_quantiles(values)
        self.assertEqual(len(q), 1001)
        self.assertAlmostEqual(algorithm.percentile_from_quantiles(500.0, q), 0.5, delta=0.01)
        self.assertEqual(algorithm.percentile_from_quantiles(-5.0, q), 0.0)
        self.assertEqual(algorithm.percentile_from_quantiles(5000.0, q), 1.0)


def _scene_score(sid, pct, n_events=0):
    return models.SceneScore(id=sid, raw=pct, restash_score=algorithm.to_restash_score(pct),
                             percentile=pct, n_events=n_events, wildcard=False,
                             components={})


def _library_scores(n):
    return {str(i): _scene_score(str(i), i / (n - 1)) for i in range(n)}


class WildcardPlacementTest(unittest.TestCase):
    def test_fixed_count_lands_just_under_top_rank_at_scale(self):
        cfg = config.Settings()
        scores = _library_scores(144_500)
        real_desc = sorted((s.restash_score for s in scores.values()), reverse=True)
        algorithm._apply_wildcards(scores, cfg, "2026-10-19")
        wild = [s for s in scores.values() if s.wildcard]
        self.assertEqual(len(wild), cfg.wildcard_count)
        floor = real_desc[cfg.wildcard_top_rank + cfg.wildcard_count]
        for s in wild:
            self.assertTrue(cfg.wildcard_pool_low <= s.percentile <= cfg.wildcard_pool_high)
            self.assertGreaterEqual(s.restash_score, floor)
        # the old 85-95 band sat thousands of ranks down at this size
        self.assertGreater(sum(1 for v in real_desc if v > 95), 5000)
        self.assertTrue(all(s.restash_score > 95 for s in wild))

    def test_small_library_places_by_rank(self):
        cfg = config.Settings(wildcard_count=5, wildcard_top_rank=10)
        scores = _library_scores(1000)
        algorithm._apply_wildcards(scores, cfg, "2026-10-19")
        real = sorted((s.restash_score for s in scores.values() if not s.wildcard),
                      reverse=True)
        wild = sorted((s.restash_score for s in scores.values() if s.wildcard),
                      reverse=True)
        self.assertEqual(wild, sorted(real[9:14], reverse=True))

    def test_count_zero_disables_and_pool_caps(self):
        scores = _library_scores(100)
        algorithm._apply_wildcards(scores, config.Settings(wildcard_count=0), "d")
        self.assertFalse(any(s.wildcard for s in scores.values()))
        algorithm._apply_wildcards(scores, config.Settings(wildcard_count=1000), "d")
        pool = sum(1 for s in scores.values() if 0.40 <= s.percentile <= 0.70)
        self.assertEqual(sum(1 for s in scores.values() if s.wildcard), pool)

    def test_plugin_settings_map(self):
        cfg = config.Settings.from_plugin_settings({"wildcardCount": 7,
                                                    "wildcardTopRank": "30"})
        self.assertEqual((cfg.wildcard_count, cfg.wildcard_top_rank), (7, 30))


class PerformerTermsTest(unittest.TestCase):
    NOW = datetime(2026, 10, 19, tzinfo=timezone.utc)

    def _scene(self, sid, pid, played_days_ago=None):
        plays = ([self.NOW - timedelta(days=played_days_ago)]
                 if played_days_ago is not None else [])
        return models.SceneData(
            id=sid, title=sid, play_history=plays, o_history=[],
            play_count=len(plays), o_counter=0, play_duration=1800.0 * len(plays),
            resume_time=None, last_played_at=plays[0] if plays else None,
            file_duration=1800.0, height=1080, marker_count=0, organized=False,
            date=None, created_at=self.NOW - timedelta(days=400), rating100=None,
            tag_ids=[], performer_ids=[pid], studio_id=None, custom_fields={},
            has_file=True)

    def _perf(self, pid):
        return models.PerformerData(id=pid, name=pid, favorite=False, rating100=None,
                                    o_counter=0, scene_count=0, tag_ids=[],
                                    created_at=self.NOW - timedelta(days=400),
                                    custom_fields={})

    def _score(self, scenes, scene_scores, cfg):
        perfs = [self._perf(p) for p in sorted({s.performer_ids[0] for s in scenes})]
        aff = {"performers": {}, "tags": {}, "studios": {}}
        return algorithm.score_performers(perfs, scenes, scene_scores, aff, cfg, self.NOW)

    def test_fresh_term_is_normalized_by_rediscovery_bonus(self):
        scenes = [self._scene("a", "p1", played_days_ago=1000),
                  self._scene("b", "p2", played_days_ago=1)]
        scores = {"a": _scene_score("a", 0.5, 1), "b": _scene_score("b", 0.5, 1)}
        for bonus in (0.25, 0.40, 1.0):
            out = self._score(scenes, scores, config.Settings(rediscovery_bonus=bonus))
            self.assertAlmostEqual(out["p1"].components["fresh"], 1.0)
            self.assertAlmostEqual(out["p2"].components["fresh"], 0.0)

    def test_wildcard_override_does_not_inflate_performer(self):
        cfg = config.Settings()
        scenes = [self._scene(f"s{i}", f"p{i % 4}") for i in range(40)]
        scores = {s.id: _scene_score(s.id, i / 39) for i, s in enumerate(scenes)}
        before = self._score(scenes, scores, cfg)
        for sid in ("s20", "s21", "s22"):          # mid-pack scenes of p0..p2
            scores[sid].restash_score, scores[sid].wildcard = 99, True
        after = self._score(scenes, scores, cfg)
        for pid in before:
            self.assertEqual(before[pid].raw, after[pid].raw)
            self.assertEqual(before[pid].restash_score, after[pid].restash_score)


class RefreshTest(TempPathsMixin, unittest.TestCase):
    def test_refresh_without_cache_runs_full_and_writes_cache(self):
        stash = FakeStash()
        self.assertEqual(self.run_task(stash, "refresh"), 0)
        st = state.load_state(self.state_path)
        self.assertTrue(state.is_valid(st, config.Settings())[0])
        self.assertEqual(len(st["raw_quantiles"]), 1001)
        self.assertTrue(all("restash_score" in s["custom_fields"]
                            for s in stash.scenes.values()))

    def test_refresh_counts_new_watch_data_and_new_scenes(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        cached_aff = state.load_state(self.state_path)["affinities"]
        # an unwatched scene gets heavy, old-enough-to-be-past-cooldown engagement
        target = next(s for s in stash.scenes.values() if not s["play_history"])
        before = int(target["custom_fields"]["restash_score"])
        when = _iso(datetime.now(timezone.utc) - timedelta(days=200))
        target.update(play_history=[when] * 6, o_history=[when] * 6, play_count=6,
                      o_counter=6, play_duration=6 * 1800.0, last_played_at=when)
        stash.add_scene("999", random.Random(1), datetime.now(timezone.utc))

        self.assertEqual(self.run_task(stash, "refresh"), 0)
        self.assertGreater(int(target["custom_fields"]["restash_score"]), before)
        self.assertIn("restash_score", stash.scenes["999"]["custom_fields"])
        self.assertEqual(state.load_state(self.state_path)["affinities"], cached_aff)

    def test_second_run_same_day_writes_nothing(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        stash.calls.clear()
        self.run_task(stash, "refresh")
        self.assertEqual(stash.mutations(), [])


class HookTest(TempPathsMixin, unittest.TestCase):
    def full_library_reads(self, stash):
        return [q for q, v in stash.calls
                if ("findScenes" in q and "scene_filter" not in v)
                or "findPerformers" in q]

    def test_scene_hook_scores_scene_then_its_performers(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        scene = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        pid = scene["performers"][0]["id"]
        stash.performers[pid]["custom_fields"].clear()   # force a performer write
        stash.calls.clear()

        self.assertEqual(self.run_hook(stash, "500"), 0)
        score = int(stash.scenes["500"]["custom_fields"]["restash_score"])
        self.assertTrue(1 <= score <= 100)
        self.assertIn("restash_score", stash.performers[pid]["custom_fields"])
        self.assertEqual(self.full_library_reads(stash), [])
        written = [[v["id"] for v in m[1].values()] for m in stash.mutations()]
        self.assertEqual(written, [["500"], [pid]])

    def test_scene_hook_scores_performer_created_by_the_same_scrape(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        stash.add_performer("77")
        scene = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        scene["performers"] = [{"id": "77"}]

        self.assertEqual(self.run_hook(stash, "500"), 0)
        cf = stash.performers["77"]["custom_fields"]
        self.assertEqual(json.loads(cf["restash_components"])["n_scene_vals"], 1)

    def test_performer_hook_scores_new_performer_without_scenes(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        stash.add_performer("77")
        stash.add_performer("78", favorite=True)
        stash.calls.clear()

        self.assertEqual(self.run_hook(stash, "77", "Performer.Create.Post"), 0)
        self.assertEqual(self.run_hook(stash, "78", "Performer.Create.Post"), 0)
        plain = int(stash.performers["77"]["custom_fields"]["restash_score"])
        fav = int(stash.performers["78"]["custom_fields"]["restash_score"])
        self.assertTrue(1 <= plain <= 100)
        self.assertGreaterEqual(fav, 75)          # favorite_percentile_floor
        self.assertEqual(self.full_library_reads(stash), [])
        self.assertEqual(len(stash.mutations()), 2)

    def test_performer_hook_matches_full_run_score(self):
        # quantile placement converges on the exact ranking as the library grows;
        # 40 performers keeps the small-N rank-method difference within a few points
        stash = FakeStash(n_scenes=400, n_performers=40, seed=40)
        self.run_task(stash, "full")
        for pid, perf in stash.performers.items():
            full = int(perf["custom_fields"]["restash_score"])
            perf["custom_fields"].clear()
            self.run_hook(stash, pid, "Performer.Create.Post")
            hook = int(perf["custom_fields"]["restash_score"])
            self.assertLessEqual(abs(hook - full), 3, f"performer {pid}")

    def test_performer_hook_skips_excluded_and_old_cache(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        stash.exclude_tag_id = "99"
        stash.add_performer("77", tag_ids=["99"])
        self.run_hook(stash, "77", "Performer.Create.Post")
        self.assertEqual(stash.performers["77"]["custom_fields"], {})

        stash.exclude_tag_id = None
        st = state.load_state(self.state_path)
        st.pop("perf_quantiles")                 # cache written before 0.7.0
        Path(self.state_path).write_text(json.dumps(st))
        stash.calls.clear()
        self.assertEqual(self.run_hook(stash, "77", "Performer.Create.Post"), 0)
        self.assertEqual(stash.mutations(), [])

    def test_scene_hook_leaves_bare_scan_scene_for_refresh(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        scene = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        scene.update(performers=[], tags=[], studio=None)   # fresh scan, pre-Identify
        stash.calls.clear()

        self.assertEqual(self.run_hook(stash, "500"), 0)
        self.assertEqual(stash.mutations(), [])
        self.assertEqual(scene["custom_fields"], {})

        # Identify fills it in; the next Quick Refresh scores it
        scene.update(performers=[{"id": "1"}], tags=[{"id": "2"}], studio={"id": "1"})
        self.run_task(stash, "refresh")
        self.assertIn("restash_score", scene["custom_fields"])

    def test_scene_hook_scores_scene_with_any_metadata(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        for sid, meta in (("501", {"performers": [], "studio": None}),
                          ("502", {"tags": [], "studio": None}),
                          ("503", {"performers": [], "tags": []})):
            scene = stash.add_scene(sid, random.Random(int(sid)), datetime.now(timezone.utc))
            scene.update(meta)
            self.run_hook(stash, sid)
            self.assertIn("restash_score", scene["custom_fields"], sid)

    def test_organized_update_scores_scene_and_its_performers(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        stash.add_performer("77")                      # created by Identify: no hook
        scene = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        scene.update(performers=[], tags=[], studio=None)
        self.run_hook(stash, "500")                    # scan create: left unscored
        self.assertEqual(scene["custom_fields"], {})

        scene.update(performers=[{"id": "77"}], tags=[{"id": "2"}],
                     studio={"id": "1"}, organized=True)
        self.assertEqual(self.run_hook(stash, "500", "Scene.Update.Post"), 0)
        self.assertIn("restash_score", scene["custom_fields"])
        self.assertIn("restash_score", stash.performers["77"]["custom_fields"])

    def test_update_hook_ignores_unorganized_scene(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        scene = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        stash.calls.clear()
        self.run_hook(stash, "500", "Scene.Update.Post")
        self.assertEqual(stash.mutations(), [])
        self.assertEqual(scene["custom_fields"], {})

    def test_hook_without_cache_skips(self):
        stash = FakeStash()
        self.assertEqual(self.run_hook(stash, "1"), 0)
        self.assertEqual(stash.mutations(), [])
        self.assertNotIn("restash_score", stash.scenes["1"]["custom_fields"])

    def test_hook_ignores_other_events(self):
        stash = FakeStash()
        self.assertEqual(self.run_hook(stash, "1", "Tag.Create.Post"), 0)
        self.assertEqual(stash.calls, [])


def _scene(sid, performers=(), tags=(), studio=None, rating100=None, **kw):
    fields = dict(id=sid, title=sid, play_history=[], o_history=[], play_count=0,
                  o_counter=0, play_duration=0.0, resume_time=None, last_played_at=None,
                  file_duration=1800.0, height=1080, marker_count=0, organized=False,
                  date=None, created_at=datetime.now(timezone.utc), rating100=rating100,
                  tag_ids=list(tags), performer_ids=list(performers), studio_id=studio,
                  custom_fields={}, has_file=True)
    fields.update(kw)
    return models.SceneData(**fields)


def _rate_by_performer(stash):
    """Rate every scene by its performer (P1 1★ ... P5 5★), so there is taste to learn."""
    for sc in stash.scenes.values():
        pid = int(sc["performers"][0]["id"])
        sc["rating100"] = 20 * (1 + (pid - 1) % 5)


class RatingModelTest(unittest.TestCase):
    def test_own_ratings_skip_restash_mirror_and_read_backup(self):
        mine = _scene("1", rating100=80, custom_fields={"restash_score": 63})
        mirrored = _scene("2", rating100=63, custom_fields={"restash_score": 63})
        unrated = _scene("3")
        self.assertEqual(rating_model.own_scene_ratings([mine, mirrored, unrated]),
                         {"1": 80})
        # mirror on: the backup holds the user's ratings, even one equal to the score
        backup = {"1": 90, "2": 63}
        self.assertEqual(rating_model.own_scene_ratings([mine, mirrored, unrated], backup),
                         {"1": 90, "2": 63})

    def test_swipes_teach_nothing(self):
        now = datetime.now(timezone.utc)
        swipe = _scene("1", play_count=1, play_history=[now], play_duration=60.0)
        watched = _scene("2", play_count=1, play_history=[now], play_duration=1700.0)
        self.assertIsNone(rating_model.behaviour_score(swipe))
        self.assertGreater(rating_model.behaviour_score(watched), 0.4)

    def test_learns_performer_and_tag_taste_and_beats_average(self):
        rng = random.Random(5)
        scenes = []
        for i in range(300):
            p = rng.randrange(10)
            t = rng.randrange(6)
            stars = 1 + p * 0.4 + (0.5 if t == 0 else 0.0) + rng.gauss(0, 0.2)
            scenes.append(_scene(str(i), [f"p{p}"], [f"t{t}", "common"], "s1",
                                 rating100=int(20 * min(5, max(1, stars)))))
        fitted = rating_model.fit_library(scenes)
        self.assertTrue(fitted["usable"])
        cv = fitted["cv"]
        self.assertEqual(cv["n"], 300)
        self.assertLess(cv["mae_model"], 0.5 * cv["mae_base"])
        new_fav = _scene("n1", ["p9"], ["t0"], "s1")
        new_meh = _scene("n2", ["p0"], ["t3"], "s1")
        self.assertGreater(rating_model.predict(fitted, new_fav), 4.0)
        self.assertLess(rating_model.predict(fitted, new_meh), 2.0)
        # "common" is on every scene: above maxTagShare, so it gets no weight
        self.assertNotIn("t:common", fitted["weights"])

    def test_parent_studio_is_a_feature(self):
        scene = _scene("1", studio="s1", studio_parent_id="net")
        keys = [k for k, _ in rating_model.scene_features(scene)]
        self.assertEqual(keys, ["s:s1", "s:net"])

    def test_too_few_ratings_is_not_used(self):
        scenes = [_scene(str(i), ["p1"], rating100=80) for i in range(rating_model.MIN_RATED - 1)]
        fitted = rating_model.fit_library(scenes)
        self.assertIsNone(fitted["cv"])
        self.assertIsNone(rating_model.usable(fitted))


class RatingModelPipelineTest(TempPathsMixin, unittest.TestCase):
    def test_full_run_caches_model_and_hook_scores_with_it(self):
        stash = FakeStash(n_scenes=200, n_performers=10)
        _rate_by_performer(stash)
        self.assertEqual(self.run_task(stash, "full"), 0)
        fitted = state.load_state(self.state_path)["rating_model"]
        self.assertTrue(fitted["usable"])
        self.assertLess(fitted["cv"]["mae_model"], fitted["cv"]["mae_base"])

        loved = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        loved["performers"] = [{"id": "5"}]
        disliked = stash.add_scene("501", random.Random(3), datetime.now(timezone.utc))
        disliked["performers"] = [{"id": "6"}]
        self.run_hook(stash, "500")
        self.run_hook(stash, "501")
        comp = {sid: json.loads(stash.scenes[sid]["custom_fields"]["restash_components"])
                for sid in ("500", "501")}
        self.assertGreater(comp["500"]["rating_pred"], 4.0)
        self.assertLess(comp["501"]["rating_pred"], 2.0)
        self.assertGreater(int(stash.scenes["500"]["custom_fields"]["restash_score"]),
                           int(stash.scenes["501"]["custom_fields"]["restash_score"]))

    def test_mirrored_ratings_are_not_learned_from(self):
        stash = FakeStash(n_scenes=200, n_performers=10)
        self.run_task(stash, "full")
        for sc in stash.scenes.values():   # what the rating100 mirror leaves behind
            sc["rating100"] = int(sc["custom_fields"]["restash_score"])
        self.run_task(stash, "full")
        self.assertEqual(state.load_state(self.state_path)["rating_model"]["n_rated"], 0)

    def test_refresh_reuses_cached_model(self):
        stash = FakeStash(n_scenes=200, n_performers=10)
        _rate_by_performer(stash)
        self.run_task(stash, "full")
        cached = state.load_state(self.state_path)["rating_model"]
        for sc in stash.scenes.values():
            sc["rating100"] = None
        self.run_task(stash, "refresh")
        self.assertEqual(state.load_state(self.state_path)["rating_model"], cached)

    def test_dry_run_reports_holdout_mae(self):
        stash = FakeStash(n_scenes=200, n_performers=10)
        _rate_by_performer(stash)
        self.assertEqual(self.run_task(stash, "dry"), 0)
        text = restash._dry_run_report_path().read_text()
        self.assertIn("=== RATING MODEL", text)
        self.assertRegex(text, r"MAE \d\.\d{3}★ vs \d\.\d{3}★ for your average")
        self.assertIn("used: takes 100%", text)

    def test_weight_zero_skips_the_model(self):
        stash = FakeStash(n_scenes=200, n_performers=10)
        _rate_by_performer(stash)
        with mock.patch.object(stash_io, "connect", lambda conn: stash):
            restash.run({"args": {"mode": "full"}, "server_connection": {},
                         "plugin_config": {"ratingModelWeight": 0}})
        self.assertIsNone(state.load_state(self.state_path)["rating_model"])
        comp = json.loads(stash.scenes["1"]["custom_fields"]["restash_components"])
        self.assertIsNone(comp["rating_pred"])


TIERS = [{"id": "S", "low": 90}, {"id": "A", "low": 80}, {"id": "F", "low": 1}]


def _tier_db(folder, placements, inactive=(), version=1):
    """A Tier Maker database holding {kind: {item: tier}}."""
    path = Path(folder) / "tier-maker.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(f"""
        CREATE TABLE boards(kind TEXT PRIMARY KEY, rev INTEGER, tiers TEXT, history TEXT);
        CREATE TABLE placements(kind TEXT, item TEXT, tier TEXT, pos INTEGER);
        CREATE TABLE inactive_placements(kind TEXT, item TEXT);
        CREATE VIEW active_placements AS SELECT p.* FROM placements p WHERE NOT EXISTS (
          SELECT 1 FROM inactive_placements i WHERE i.kind=p.kind AND i.item=p.item);
        PRAGMA user_version={version};""")
    for kind in tier_maker.KINDS:
        db.execute("INSERT INTO boards VALUES(?,0,?,'[]')", (kind, json.dumps(TIERS)))
        db.executemany("INSERT INTO placements VALUES(?,?,?,0)",
                       [(kind, i, t) for i, t in placements.get(kind, {}).items()])
    db.executemany("INSERT INTO inactive_placements VALUES(?,?)", inactive)
    db.commit()
    db.close()
    return path


class TierMakerReadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = config.Settings()

    def test_middle_of_each_tier_without_inactive_items(self):
        db = _tier_db(self.tmp, {"scenes": {"1": "S", "2": "A", "3": "F", "4": "S"},
                                 "studios": {"9": "gone"}}, inactive=[("scenes", "4")])
        before = db.read_bytes()
        got = tier_maker.load(self.cfg, db)
        self.assertEqual(got["scenes"], {"1": 95, "2": 84, "3": 40})
        self.assertEqual(got["studios"], {})
        self.assertEqual(db.read_bytes(), before)

    def test_reads_wal_database_idle_and_in_use(self):
        path = _tier_db(self.tmp, {"scenes": {"1": "S"}})
        db = sqlite3.connect(path)
        db.execute("PRAGMA journal_mode=WAL")
        db.close()
        self.assertEqual(tier_maker.load(self.cfg, path)["scenes"], {"1": 95})
        self.assertEqual([p.name for p in self.tmp.iterdir()], [path.name])
        db = sqlite3.connect(path)   # Tier Maker open, newest placement only in the log
        self.addCleanup(db.close)
        db.execute("INSERT INTO placements VALUES('scenes','2','A',0)")
        db.commit()
        self.assertEqual(tier_maker.load(self.cfg, path)["scenes"], {"1": 95, "2": 84})

    def test_off_missing_unsupported_or_broken_is_empty(self):
        empty = {k: {} for k in tier_maker.KINDS}
        db = _tier_db(self.tmp, {"scenes": {"1": "S"}})
        self.assertEqual(tier_maker.load(config.Settings(ignore_tier_maker=True), db), empty)
        self.assertEqual(tier_maker.load(self.cfg, self.tmp / "nope.sqlite3"), empty)
        db.unlink()
        self.assertEqual(tier_maker.load(
            self.cfg, _tier_db(self.tmp, {"scenes": {"1": "S"}}, version=2)), empty)
        db.write_bytes(b"not a database, but long enough to be read as one" * 40)
        self.assertEqual(tier_maker.load(self.cfg, db), empty)

    def test_found_beside_restash_or_one_folder_down(self):
        self.assertIsNone(tier_maker.find_database(self.tmp))
        nested = self.tmp / "source" / "stash-tier-maker" / "data"
        nested.mkdir(parents=True)
        (nested / "tier-maker.sqlite3").touch()
        self.assertEqual(tier_maker.find_database(self.tmp), nested / "tier-maker.sqlite3")


class TierMakerScoringTest(TempPathsMixin, unittest.TestCase):
    def affinities(self):
        return state.load_state(self.state_path)["affinities"]

    def test_tiers_nudge_performers_and_studios(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        plain = self.affinities()
        self.tier_db = _tier_db(self._tmp.name, {"performers": {"3": "S", "4": "F"},
                                                 "studios": {"1": "S", "2": "F"}})
        self.run_task(stash, "full")
        tiered = self.affinities()
        for cls, up, down in (("performers", "3", "4"), ("studios", "1", "2")):
            self.assertGreater(tiered[cls][up], plain[cls][up])
            self.assertLess(tiered[cls][down], plain[cls][down])
        self.assertAlmostEqual(tiered["studios"]["3"], plain["studios"]["3"])

    def test_scene_tier_counts_at_next_refresh(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        self.tier_db = _tier_db(self._tmp.name, {"scenes": {"5": "S"}})
        self.run_task(stash, "refresh")
        comp = json.loads(stash.scenes["5"]["custom_fields"]["restash_components"])
        self.assertEqual(comp["rating_prior"], 0.45)

    def test_tiers_feed_the_rating_model_and_win_over_the_backup(self):
        stash = FakeStash(n_scenes=200, n_performers=10)
        tier = lambda sc: "S" if int(sc["performers"][0]["id"]) > 5 else "F"  # noqa: E731
        self.tier_db = _tier_db(self._tmp.name, {
            "scenes": {sid: tier(sc) for sid, sc in stash.scenes.items()}})
        ratings_backup.write_backup(ratings_backup.default_backup_path(),
                                    scenes={sid: 50 for sid in stash.scenes},
                                    performers={}, written_at="", rotate=False)
        _run_with(self, stash, "full", mirrorToRating100=True)
        fitted = state.load_state(self.state_path)["rating_model"]
        self.assertEqual(fitted["n_rated"], 200)
        self.assertTrue(fitted["usable"])

    def test_dry_run_lists_tiers(self):
        self.tier_db = _tier_db(self._tmp.name, {"scenes": {"5": "S"}, "studios": {"1": "A"}})
        self.run_task(FakeStash(), "dry")
        text = restash._dry_run_report_path().read_text()
        self.assertRegex(text, r"rated  95 -> score \d+  S5")
        self.assertIn("studios: 1 ", text)


def _run_with(case, stash, mode, **plugin_config):
    with mock.patch.object(stash_io, "connect", lambda conn: stash):
        case.assertEqual(restash.run({"args": {"mode": mode}, "server_connection": {},
                                      "plugin_config": plugin_config}), 0)


class PerformerMirrorTest(TempPathsMixin, unittest.TestCase):
    def ratings(self, stash):
        return {k: p["rating100"] for k, p in stash.performers.items()}

    def test_mirror_leaves_performers_alone_unless_asked(self):
        stash = FakeStash()
        for p in stash.performers.values():
            p["rating100"] = 42
        _run_with(self, stash, "full", mirrorToRating100=True)
        self.assertEqual(set(self.ratings(stash).values()), {42})
        for sc in stash.scenes.values():
            self.assertEqual(sc["rating100"], int(sc["custom_fields"]["restash_score"]))
        _run_with(self, stash, "full", mirrorToRating100=True, mirrorPerformerRatings=True)
        for p in stash.performers.values():
            self.assertEqual(p["rating100"], int(p["custom_fields"]["restash_score"]))

    def test_only_ratings_changed_since_the_mirror_are_learned_from(self):
        stash = FakeStash()
        stash.performers["1"]["rating100"] = 77          # the user's, goes to the backup
        on = {"mirrorToRating100": True, "respectManualRatings": True}
        _run_with(self, stash, "full", mirrorPerformerRatings=True, **on)
        stash.performers["2"]["rating100"] += 3          # a HotOrNot match after the run

        seen = []
        real = algorithm.build_affinities
        def spy(scenes, now, cfg, favorites, ratings, *a, **k):
            seen.append(ratings)
            return real(scenes, now, cfg, favorites, ratings, *a, **k)
        with mock.patch.object(algorithm, "build_affinities", spy):
            _run_with(self, stash, "full", **on)
            left = self.ratings(stash)
            # scores move on while the ratings Restash left stay behind
            for p in stash.performers.values():
                p["custom_fields"]["restash_score"] = 1
            stash.performers["3"]["rating100"] += 5
            _run_with(self, stash, "full", **on)
        self.assertEqual(seen[0], {"1": 77, "2": left["2"]})
        self.assertEqual(seen[1], {"1": 77, "2": left["2"], "3": left["3"] + 5})

    def test_dry_run_records_nothing(self):
        stash = FakeStash()
        on = {"mirrorToRating100": True, "respectManualRatings": True}
        _run_with(self, stash, "full", mirrorPerformerRatings=True, **on)
        _run_with(self, stash, "dry", **on)
        self.assertFalse(Path(ratings_backup.default_mirrored_path()).exists())
        _run_with(self, stash, "full", **on)
        self.assertTrue(Path(ratings_backup.default_mirrored_path()).exists())
        _run_with(self, stash, "full", mirrorPerformerRatings=True, **on)
        self.assertFalse(Path(ratings_backup.default_mirrored_path()).exists())


class IgnoredGendersTest(TempPathsMixin, unittest.TestCase):
    def test_setting_parse(self):
        self.assertEqual(config.Settings().ignored_gender_set(), {"MALE"})
        cfg = config.Settings.from_plugin_settings(
            {"ignoredGenders": "male, transgender-female"})
        self.assertEqual(cfg.ignored_gender_set(), {"MALE", "TRANSGENDER_FEMALE"})
        none = config.Settings.from_plugin_settings({"ignoredGenders": "NONE"})
        self.assertEqual(none.ignored_gender_set(), frozenset())
        blank = config.Settings.from_plugin_settings({"ignoredGenders": "  "})
        self.assertEqual(blank.ignored_gender_set(), {"MALE"})

    def test_full_and_refresh_skip_and_clear_ignored_gender(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        self.assertIn("restash_score", stash.performers["2"]["custom_fields"])
        stash.performers["2"]["gender"] = "MALE"
        stash.performers["3"]["gender"] = "FEMALE"

        self.run_task(stash, "refresh")
        self.assertNotIn("restash_score", stash.performers["2"]["custom_fields"])
        self.assertIn("restash_score", stash.performers["3"]["custom_fields"])
        self.assertEqual(stash.performers["2"]["tags"], [])   # no tag written

    def test_hooks_skip_ignored_gender(self):
        stash = FakeStash()
        self.run_task(stash, "full")
        stash.add_performer("77", gender="MALE")
        stash.add_performer("78", gender="FEMALE")
        self.run_hook(stash, "77", "Performer.Create.Post")
        self.run_hook(stash, "78", "Performer.Create.Post")
        self.assertEqual(stash.performers["77"]["custom_fields"], {})
        self.assertIn("restash_score", stash.performers["78"]["custom_fields"])

        scene = stash.add_scene("500", random.Random(3), datetime.now(timezone.utc))
        scene["performers"] = [{"id": "77"}, {"id": "78"}]
        stash.performers["78"]["custom_fields"].clear()
        self.run_hook(stash, "500")
        self.assertEqual(stash.performers["77"]["custom_fields"], {})
        self.assertIn("restash_score", stash.performers["78"]["custom_fields"])

    def test_none_scores_everyone(self):
        stash = FakeStash()
        stash.performers["2"]["gender"] = "MALE"
        with mock.patch.object(stash_io, "fetch_plugin_settings",
                               lambda s, pid: {"ignoredGenders": "NONE"}):
            self.run_task(stash, "full")
        self.assertIn("restash_score", stash.performers["2"]["custom_fields"])


class EntryFilterTest(unittest.TestCase):
    """entry.py drops uninteresting Scene.Update.Post events before restash loads."""

    def hook(self, typ, fields=None, inp=None):
        ctx = {"type": typ, "id": 1}
        if fields is not None:
            ctx["inputFields"] = fields
        if inp is not None:
            ctx["input"] = inp
        return {"args": {"hookContext": ctx}}

    def test_wanted(self):
        import entry
        self.assertTrue(entry.wanted({"args": {"mode": "refresh"}}))
        self.assertTrue(entry.wanted(self.hook("Scene.Create.Post")))
        self.assertTrue(entry.wanted(self.hook("Performer.Create.Post")))
        self.assertTrue(entry.wanted(self.hook(
            "Scene.Update.Post", ["id", "organized"], {"id": "1", "organized": True})))
        self.assertTrue(entry.wanted(self.hook(          # Identify-style, no field list
            "Scene.Update.Post", None, {"organized": True})))
        # Restash's own score writes, an un-organize, and other edits are dropped
        self.assertFalse(entry.wanted(self.hook(
            "Scene.Update.Post", ["id", "custom_fields", "rating100"],
            {"id": "1", "custom_fields": {"partial": {}}, "rating100": 50})))
        self.assertFalse(entry.wanted(self.hook(
            "Scene.Update.Post", ["id", "organized"], {"id": "1", "organized": False})))
        self.assertFalse(entry.wanted(self.hook(
            "Scene.Update.Post", ["id", "title"], {"id": "1", "title": "x",
                                                   "organized": True})))

    def test_dropped_event_never_imports_restash(self):
        payload = json.dumps(self.hook("Scene.Update.Post", ["id", "custom_fields"],
                                       {"id": "1", "custom_fields": {}}))
        code = ("import io, sys; sys.path.insert(0, sys.argv[1]); import entry; "
                "rc = entry.main(io.StringIO(sys.argv[2])); "
                "loaded = [m for m in ('restash', 'stashapi', 'algorithm') if m in sys.modules]; "
                "print(rc, loaded)")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(RESTASH_DIR), payload],
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, "0 []")


class DisablePluginsTest(TempPathsMixin, unittest.TestCase):
    def test_standalone_disable_is_undone_by_next_scoring_run(self):
        stash = FakeStash()
        self.run_task(stash, "disable-plugins")
        self.assertFalse(stash.plugins["other_a"])
        self.assertTrue(stash.plugins["restash"])
        self.assertTrue(self.disabled_path.exists())

        self.run_task(stash, "dry")
        self.assertTrue(stash.plugins["other_a"] and stash.plugins["other_b"])
        self.assertFalse(stash.plugins["already_off"])
        self.assertFalse(self.disabled_path.exists())

    def test_record_from_interrupted_run_is_restored(self):
        stash = FakeStash()
        stash.plugins["other_a"] = False
        self.disabled_path.write_text(json.dumps(["other_a", "uninstalled"]))
        self.run_task(stash, "refresh")
        self.assertTrue(stash.plugins["other_a"])
        self.assertNotIn("uninstalled", stash.plugins)
        self.assertFalse(self.disabled_path.exists())

    def test_setting_disables_during_run_and_restores_after(self):
        stash = FakeStash()
        seen = {}
        real_full = restash._run_full

        def spy(st, settings):
            seen.update(st.plugins)
            return real_full(st, settings)

        with mock.patch.object(restash, "_run_full", spy), \
                mock.patch.object(stash_io, "fetch_plugin_settings",
                                  lambda s, pid: {"disablePluginsBeforeRun": True}):
            self.run_task(stash, "full")
        self.assertFalse(seen["other_a"])
        self.assertTrue(stash.plugins["other_a"])
        self.assertFalse(stash.plugins["already_off"])


    def spy_full(self, seen, fail=False):
        real_full = restash._run_full

        def spy(st, settings):
            seen.update(st.plugins)
            if fail:
                raise RuntimeError("boom")
            return real_full(st, settings)
        return mock.patch.object(restash, "_run_full", spy)

    def test_own_hooks_paused_during_scoring_run(self):
        stash = FakeStash()               # disablePluginsBeforeRun is off by default
        seen = {}
        with self.spy_full(seen):
            self.assertEqual(self.run_task(stash, "full"), 0)
        self.assertFalse(seen["restash"])        # its own score writes fire no hooks
        self.assertTrue(seen["other_a"])         # others untouched without the setting
        self.assertTrue(stash.plugins["restash"])
        self.assertFalse(self.disabled_path.exists())

    def test_own_hooks_come_back_when_the_run_fails(self):
        stash = FakeStash()
        seen = {}
        with self.spy_full(seen, fail=True), self.assertRaises(RuntimeError):
            self.run_task(stash, "full")
        self.assertFalse(seen["restash"])
        self.assertTrue(stash.plugins["restash"])
        self.assertFalse(self.disabled_path.exists())

    def test_already_disabled_restash_stays_disabled(self):
        stash = FakeStash()
        stash.plugins["restash"] = False          # e.g. a tools/run_local.py dev run
        self.run_task(stash, "full")
        self.assertFalse(stash.plugins["restash"])

    def test_non_scoring_modes_do_not_pause_restash(self):
        stash = FakeStash()
        self.run_task(stash, "backup-ratings")
        self.assertFalse(any("setPluginsEnabled" in q for q, _ in stash.calls))
        self.assertTrue(stash.plugins["restash"])

if __name__ == "__main__":
    unittest.main()
