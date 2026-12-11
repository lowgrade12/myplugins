#!/usr/bin/env python3
"""JAV Performer Names: give performers created from JAVStash an English name.

For a performer with a JAVStash stash ID, no StashDB stash ID, and a Japanese name:
  1. Search StashDB (through Stash, which uses its saved API key) by the Japanese
     name and by any English alias.
     - Certain match (the StashDB performer links to this JAVStash performer, or
       has the exact Japanese name and the same birthdate): add the StashDB stash
       ID and use StashDB's name.
     - Japanese name matches but the birthdate doesn't: don't link, tag for review.
  2. Without a certain StashDB match, use the first English alias, or failing
     that a machine translation of the Japanese name (tagged for review).
  3. The Japanese name moves into the aliases.
Anything that would clash with another performer is tagged for review instead.
"""

import json
import re
import sys
import urllib.parse
import urllib.request

from stashapi import log
from stashapi.stashapp import StashInterface

JAVSTASH = "https://javstash.org/graphql"
STASHDB = "https://stashdb.org/graphql"
REVIEW_TAG = "JAV Name Review"
TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
HTTP_TIMEOUT = 30
JAPANESE = re.compile(r"[぀-ヿ㐀-䶿一-鿿＀-￯]")

PERFORMER_FIELDS = "id name disambiguation alias_list birthdate tags { id } stash_ids { endpoint stash_id }"
FIND_PERFORMER = "query($id: ID!) { findPerformer(id: $id) { %s } }" % PERFORMER_FIELDS
SCRAPE_STASHDB = """
query($s: ScraperSourceInput!, $i: ScrapeSinglePerformerInput!) {
  scrapeSinglePerformer(source: $s, input: $i) { name disambiguation aliases birthdate urls remote_site_id }
}
"""
FIND_BY_NAME = """
query($name: String!) {
  findPerformers(performer_filter: { name: { value: $name, modifier: EQUALS } }) { performers { id name disambiguation } }
}
"""
FIND_BY_STASH_ID = """
query($id: String!) {
  findPerformers(performer_filter: { stash_id_endpoint: { endpoint: "%s", stash_id: $id, modifier: EQUALS } }) {
    performers { id name }
  }
}
""" % STASHDB
FIND_TAG = "query($n: String!) { findTags(tag_filter: { name: { value: $n, modifier: EQUALS } }) { tags { id name } } }"
CREATE_TAG = "mutation($n: String!) { tagCreate(input: { name: $n }) { id } }"
UPDATE = "mutation($i: PerformerUpdateInput!) { performerUpdate(input: $i) { id } }"
JP_PERFORMERS = """
query($page: Int!) {
  findPerformers(
    performer_filter: { stash_id_endpoint: { endpoint: "%s", modifier: NOT_NULL } }
    filter: { per_page: 200, page: $page }
  ) { count performers { id name } }
}
""" % JAVSTASH


def is_japanese(text):
    return bool(text and JAPANESE.search(text))


def split_aliases(aliases):
    """StashDB aliases come back from the scraper as one comma-separated string."""
    return [a.strip() for a in (aliases or "").split(",") if a.strip()]


def javstash_id(performer):
    return next((s["stash_id"] for s in performer["stash_ids"] if s["endpoint"] == JAVSTASH), None)


def has_stashdb(performer):
    return any(s["endpoint"] == STASHDB for s in performer["stash_ids"])


def english_alias(performer):
    return next((a for a in performer["alias_list"] if a.isascii() and a.strip()), None)


def classify(performer, candidates):
    """Split StashDB candidates into certain and uncertain matches for this performer."""
    jp_name = performer["name"]
    jav_id = javstash_id(performer)
    certain, uncertain = [], []
    for c in candidates:
        names = [c["name"]] + split_aliases(c.get("aliases"))
        links_back = bool(jav_id) and any(jav_id in u for u in c.get("urls") or [])
        same_name = jp_name in names
        same_birthdate = bool(performer.get("birthdate")) and performer["birthdate"] == c.get("birthdate")
        if links_back or (same_name and same_birthdate):
            certain.append(c)
        elif same_name:
            uncertain.append(c)
    return certain, uncertain


def translate_name(text):
    query = urllib.parse.urlencode({"client": "gtx", "sl": "ja", "tl": "en", "dt": "t", "q": text})
    req = urllib.request.Request(f"{TRANSLATE_URL}?{query}", headers={"User-Agent": "javPerformerNames (Stash plugin)"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        payload = json.load(r)
    name = "".join(seg[0] for seg in payload[0] if isinstance(seg, list) and seg[0]).strip()
    return name if name and name.isascii() else None


class Namer:
    def __init__(self, stash, dry_run=False):
        self.stash = stash
        self.dry_run = dry_run
        self._review_tag = None

    def gql(self, query, variables=None):
        return self.stash.call_GQL(query, variables or {})

    def stashdb_candidates(self, performer):
        found = {}
        queries = [performer["name"]]
        if english_alias(performer):
            queries.append(english_alias(performer))
        for q in queries:
            res = self.gql(SCRAPE_STASHDB, {"s": {"stash_box_endpoint": STASHDB}, "i": {"query": q}})
            for c in res.get("scrapeSinglePerformer") or []:
                if c.get("remote_site_id"):
                    found[c["remote_site_id"]] = c
        return list(found.values())

    def review_tag(self):
        if self._review_tag is None:
            tags = self.gql(FIND_TAG, {"n": REVIEW_TAG})["findTags"]["tags"]
            tag = next((t for t in tags if t["name"] == REVIEW_TAG), None)
            if tag:
                self._review_tag = tag["id"]
            elif self.dry_run:
                self._review_tag = "(new tag)"
            else:
                self._review_tag = self.gql(CREATE_TAG, {"n": REVIEW_TAG})["tagCreate"]["id"]
        return self._review_tag

    def name_taken(self, name, performer_id):
        others = self.gql(FIND_BY_NAME, {"name": name})["findPerformers"]["performers"]
        return any(o["id"] != performer_id and not o.get("disambiguation") for o in others)

    def process(self, performer_id):
        p = self.gql(FIND_PERFORMER, {"id": performer_id})["findPerformer"]
        if not p or not is_japanese(p["name"]) or not javstash_id(p) or has_stashdb(p):
            return None

        jp_name = p["name"]
        review, notes = False, []
        stash_ids = [{"endpoint": s["endpoint"], "stash_id": s["stash_id"]} for s in p["stash_ids"]]
        new_name, disambiguation = None, None

        certain, uncertain = classify(p, self.stashdb_candidates(p))
        if len(certain) == 1:
            match = certain[0]
            owner = self.gql(FIND_BY_STASH_ID, {"id": match["remote_site_id"]})["findPerformers"]["performers"]
            if owner:
                review = True
                notes.append(f"StashDB performer already linked to Stash performer {owner[0]['id']} ({owner[0]['name']}); possible duplicate")
            else:
                stash_ids.append({"endpoint": STASHDB, "stash_id": match["remote_site_id"]})
                new_name = match["name"]
                disambiguation = match.get("disambiguation") or None
                notes.append(f"linked StashDB {match['remote_site_id']}")
        elif certain or uncertain:
            review = True
            notes.append("StashDB has a possible match that isn't certain")

        if not new_name:
            new_name = english_alias(p)
        if not new_name:
            try:
                new_name = translate_name(jp_name)
            except Exception as e:
                log.warning(f"[JAVPerformerNames] performer {p['id']}: translation failed ({e})")
            if new_name:
                review = True
                notes.append("name machine-translated")

        update = {"id": p["id"]}
        if new_name and self.name_taken(new_name, p["id"]) and not disambiguation:
            review = True
            notes.append(f"another performer is already named {new_name}; name not changed")
            new_name = None
        if new_name:
            aliases = [a for a in p["alias_list"] if a.lower() != new_name.lower()]
            if jp_name not in aliases:
                aliases.append(jp_name)
            update.update({"name": new_name, "alias_list": aliases})
            if disambiguation and not p.get("disambiguation"):
                update["disambiguation"] = disambiguation
        if len(stash_ids) != len(p["stash_ids"]):
            update["stash_ids"] = stash_ids
        if review:
            tag_ids = [t["id"] for t in p["tags"]]
            if self.review_tag() not in tag_ids:
                update["tag_ids"] = tag_ids + [self.review_tag()]

        summary = f"performer {p['id']} {jp_name} → {new_name or '(unchanged)'}" + (f" [{'; '.join(notes)}]" if notes else "")
        if len(update) == 1:
            log.info(f"[JAVPerformerNames] {summary}: nothing to change")
            return update
        if not self.dry_run:
            self.gql(UPDATE, {"i": update})
        log.info(f"[JAVPerformerNames] {'(dry run) ' if self.dry_run else ''}{summary}")
        return update

    def process_all(self):
        page, ids = 1, []
        while True:
            res = self.gql(JP_PERFORMERS, {"page": page})["findPerformers"]
            ids += [x["id"] for x in res["performers"] if is_japanese(x["name"])]
            if page * 200 >= res["count"]:
                break
            page += 1
        log.info(f"[JAVPerformerNames] {len(ids)} JAVStash performer(s) with Japanese names")
        for i, pid in enumerate(ids, 1):
            try:
                self.process(pid)
            except Exception as e:
                log.error(f"[JAVPerformerNames] performer {pid}: {e}")
            log.progress(i / len(ids))


def main():
    data = json.loads(sys.stdin.read())
    args = data.get("args") or {}
    stash = StashInterface(data["server_connection"])
    hook = args.get("hookContext")
    if hook:
        if hook.get("type") != "Performer.Create.Post" or not hook.get("id"):
            return
        settings = stash.get_configuration().get("plugins", {}).get("javPerformerNames", {})
        if settings.get("disableHook"):
            return
        Namer(stash).process(str(hook["id"]))
    elif args.get("mode") in ("process_all", "dry_run"):
        Namer(stash, dry_run=args["mode"] == "dry_run").process_all()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.error(f"[JAVPerformerNames] {e}")
    print(json.dumps({"output": "ok"}))
