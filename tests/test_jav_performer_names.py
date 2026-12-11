import importlib.util
import sys
import types
import unittest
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

PLUGIN_PATH = Path(__file__).resolve().parents[1] / "plugins" / "javPerformerNames" / "javPerformerNames.py"
SPEC = importlib.util.spec_from_file_location("jav_performer_names", PLUGIN_PATH)
jpn = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(jpn)

JAV_ID = "01a106c2-98d5-7213-b617-9936b377358a"


def performer(name="蒼井すず", aliases=("Suzu Aoi",), birthdate="2006-05-01", stash_ids=None, tags=()):
    return {
        "id": "10",
        "name": name,
        "disambiguation": None,
        "alias_list": list(aliases),
        "birthdate": birthdate,
        "tags": [{"id": t} for t in tags],
        "stash_ids": stash_ids if stash_ids is not None else [{"endpoint": jpn.JAVSTASH, "stash_id": JAV_ID}],
    }


def candidate(name="Suzu Aoi", aliases="蒼井すず", birthdate="2006-05-01", urls=(), sid="sdb-1", disamb=None):
    return {"name": name, "aliases": aliases, "birthdate": birthdate, "urls": list(urls),
            "remote_site_id": sid, "disambiguation": disamb}


class FakeStash:
    """Answers the plugin's GraphQL calls from canned data and records updates."""

    def __init__(self, perf, candidates=(), owners=(), taken=(), tag_exists=True):
        self.perf, self.candidates, self.owners, self.taken = perf, list(candidates), list(owners), set(taken)
        self.tag_exists = tag_exists
        self.updates, self.created_tags = [], []

    def call_GQL(self, query, variables):
        if "findPerformer(id" in query:
            return {"findPerformer": self.perf}
        if "scrapeSinglePerformer" in query:
            return {"scrapeSinglePerformer": self.candidates}
        if "findTags" in query:
            return {"findTags": {"tags": [{"id": "7", "name": jpn.REVIEW_TAG}] if self.tag_exists else []}}
        if "stash_id_endpoint" in query:
            return {"findPerformers": {"performers": self.owners}}
        if "name: { value" in query:
            hit = variables["name"] in self.taken
            return {"findPerformers": {"performers": [{"id": "99", "name": variables["name"], "disambiguation": None}] if hit else []}}
        if "tagCreate" in query:
            self.created_tags.append(variables["n"])
            return {"tagCreate": {"id": "8"}}
        if "performerUpdate" in query:
            self.updates.append(variables["i"])
            return {"performerUpdate": {"id": variables["i"]["id"]}}
        raise AssertionError(f"unexpected query: {query}")


class ClassifyTests(unittest.TestCase):
    def test_link_back_url_is_certain(self):
        c = candidate(birthdate="1999-01-01", urls=[f"https://javstash.org/performers/{JAV_ID}#edits"])
        self.assertEqual(jpn.classify(performer(), [c]), ([c], []))

    def test_name_and_birthdate_is_certain(self):
        c = candidate()
        self.assertEqual(jpn.classify(performer(), [c]), ([c], []))

    def test_name_with_other_birthdate_is_uncertain(self):
        c = candidate(birthdate="2006-08-20")
        self.assertEqual(jpn.classify(performer(), [c]), ([], [c]))

    def test_name_without_birthdate_is_uncertain(self):
        c = candidate()
        self.assertEqual(jpn.classify(performer(birthdate=None), [c]), ([], [c]))

    def test_unrelated_candidate_is_ignored(self):
        self.assertEqual(jpn.classify(performer(), [candidate(name="Suzu", aliases="すず")]), ([], []))


class ProcessTests(unittest.TestCase):
    def run_process(self, stash):
        return jpn.Namer(stash).process("10")

    def test_certain_match_links_stashdb_and_renames(self):
        stash = FakeStash(performer(), [candidate()])
        self.run_process(stash)
        (u,) = stash.updates
        self.assertEqual(u["name"], "Suzu Aoi")
        self.assertEqual(u["alias_list"], ["蒼井すず"])
        self.assertIn({"endpoint": jpn.STASHDB, "stash_id": "sdb-1"}, u["stash_ids"])
        self.assertNotIn("tag_ids", u)

    def test_uncertain_match_uses_alias_and_tags_review(self):
        stash = FakeStash(performer(name="奥井千晴", aliases=["Chiharu Okui"], birthdate="2005-11-30"),
                          [candidate(name="Chiharu Okui", aliases="奥井千晴", birthdate="2006-08-20")])
        self.run_process(stash)
        (u,) = stash.updates
        self.assertEqual(u["name"], "Chiharu Okui")
        self.assertEqual(u["alias_list"], ["奥井千晴"])
        self.assertNotIn("stash_ids", u)
        self.assertEqual(u["tag_ids"], ["7"])

    def test_no_stashdb_uses_alias_without_review(self):
        stash = FakeStash(performer(name="稲森雅", aliases=["Miyabi Inamori"], birthdate="1983-11-30"))
        self.run_process(stash)
        (u,) = stash.updates
        self.assertEqual((u["name"], u["alias_list"]), ("Miyabi Inamori", ["稲森雅"]))
        self.assertNotIn("tag_ids", u)

    def test_no_alias_translates_and_tags_review(self):
        stash = FakeStash(performer(name="あみ", aliases=[]), tag_exists=False)
        with patch.object(jpn, "translate_name", return_value="Ami"):
            self.run_process(stash)
        (u,) = stash.updates
        self.assertEqual((u["name"], u["alias_list"], u["tag_ids"]), ("Ami", ["あみ"], ["8"]))
        self.assertEqual(stash.created_tags, [jpn.REVIEW_TAG])

    def test_stashdb_already_linked_elsewhere_is_review_only(self):
        stash = FakeStash(performer(), [candidate()], owners=[{"id": "55", "name": "Suzu Aoi"}], taken={"Suzu Aoi"})
        self.run_process(stash)
        (u,) = stash.updates
        self.assertEqual(set(u), {"id", "tag_ids"})

    def test_name_taken_keeps_name_and_tags_review(self):
        stash = FakeStash(performer(name="稲森雅", aliases=["Miyabi Inamori"]), taken={"Miyabi Inamori"})
        self.run_process(stash)
        (u,) = stash.updates
        self.assertEqual(set(u), {"id", "tag_ids"})

    def test_skips_english_names_and_stashdb_linked(self):
        for p in (performer(name="Suzu Aoi"),
                  performer(stash_ids=[{"endpoint": jpn.JAVSTASH, "stash_id": JAV_ID},
                                       {"endpoint": jpn.STASHDB, "stash_id": "x"}]),
                  performer(stash_ids=[])):
            stash = FakeStash(p, [candidate()])
            self.assertIsNone(self.run_process(stash))
            self.assertEqual(stash.updates, [])

    def test_dry_run_changes_nothing(self):
        stash = FakeStash(performer(), [candidate()])
        result = jpn.Namer(stash, dry_run=True).process("10")
        self.assertEqual(result["name"], "Suzu Aoi")
        self.assertEqual(stash.updates, [])


if __name__ == "__main__":
    unittest.main()
