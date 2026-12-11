#!/usr/bin/env python3
"""Translate Retitle hook: the same workflow as the UI button, run automatically.

After a scene update (Identify included), a scene that is matched on JAVStash,
has a code, and still has a Japanese title gets:
  details = English translation of "title\\n\\ndetails"
  title   = code
  tags   += JAV
The update this makes fires the hook again, but the title then equals the code,
so it stops there.
"""

import json
import re
import sys
import urllib.parse
import urllib.request

from stashapi import log
from stashapi.stashapp import StashInterface

JAVSTASH_ENDPOINT = "https://javstash.org/graphql"
JAV_TAG_NAME = "JAV"
TARGET_LANGUAGE = "en"
TRANSLATE_MAX_CHARS = 1200
TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
HTTP_TIMEOUT = 30
# Hiragana, katakana, CJK ideographs, half/full-width forms.
JAPANESE = re.compile(r"[぀-ヿ㐀-䶿一-鿿＀-￯]")

SCENE_QUERY = """
query($id: ID!) {
  findScene(id: $id) { id title details code tags { id } stash_ids { endpoint } }
}
"""
TAG_QUERY = """
query($name: String!) {
  findTags(tag_filter: { name: { value: $name, modifier: EQUALS } }) { tags { id name } }
}
"""
UPDATE_MUTATION = """
mutation($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }
"""


def split_for_translate(text):
    """Same chunking as the UI: by line, then by word for very long lines."""
    chunks, current = [], ""
    for paragraph in text.split("\n"):
        candidate = f"{current}\n{paragraph}" if current else paragraph
        if len(candidate) > TRANSLATE_MAX_CHARS and current:
            chunks.append(current)
            current = paragraph
        elif len(candidate) > TRANSLATE_MAX_CHARS:
            word_chunk = ""
            for word in paragraph.split(" "):
                word_candidate = f"{word_chunk} {word}" if word_chunk else word
                if len(word_candidate) > TRANSLATE_MAX_CHARS and word_chunk:
                    chunks.append(word_chunk)
                    word_chunk = word
                else:
                    word_chunk = word_candidate
            if word_chunk:
                chunks.append(word_chunk)
            current = ""
        else:
            current = candidate
    if current:
        chunks.append(current)
    return [c for c in chunks if c.strip()]


def translate_chunk(text):
    query = urllib.parse.urlencode(
        {"client": "gtx", "sl": "auto", "tl": TARGET_LANGUAGE, "dt": "t", "q": text}
    )
    req = urllib.request.Request(
        f"{TRANSLATE_URL}?{query}", headers={"User-Agent": "translateRetitle (Stash plugin)"}
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        payload = json.load(r)
    if not isinstance(payload, list) or not isinstance(payload[0], list):
        raise ValueError("unexpected translation response format")
    translated = "".join(seg[0] for seg in payload[0] if isinstance(seg, list) and seg[0]).strip()
    if not translated:
        raise ValueError("translation service returned empty content")
    return translated


def translate_text(text):
    return "\n".join(translate_chunk(chunk) for chunk in split_for_translate(text))


def jav_tag_id(stash):
    tags = stash.call_GQL(TAG_QUERY, {"name": JAV_TAG_NAME})["findTags"]["tags"]
    return next((t["id"] for t in tags if t["name"] == JAV_TAG_NAME), None)


def retitle(stash, scene_id):
    scene = stash.call_GQL(SCENE_QUERY, {"id": scene_id})["findScene"]
    if not scene:
        return
    title = (scene.get("title") or "").strip()
    code = (scene.get("code") or "").strip()
    details = (scene.get("details") or "").strip()
    if not code or not title or title == code:
        return
    if not any(s["endpoint"] == JAVSTASH_ENDPOINT for s in scene.get("stash_ids") or []):
        return
    # Only titles that still look like the scraped Japanese ones, so a title you
    # set yourself is left alone.
    if not JAPANESE.search(title):
        return

    composed = f"{title}\n\n{details}" if details else title
    try:
        new_details = translate_text(composed)
    except Exception as e:
        # Keep the original text so nothing is lost; the title still becomes the
        # code, so Renamer can file it.
        log.warning(f"[TranslateRetitle] scene {scene_id}: translation failed ({e}); keeping the original text.")
        new_details = composed

    tag_ids = [t["id"] for t in scene.get("tags") or []]
    jav_id = jav_tag_id(stash)
    if jav_id and jav_id not in tag_ids:
        tag_ids.append(jav_id)

    stash.call_GQL(
        UPDATE_MUTATION,
        {"input": {"id": scene_id, "title": code, "details": new_details, "tag_ids": tag_ids}},
    )
    log.info(f"[TranslateRetitle] scene {scene_id}: details translated, title set to {code}.")


def main():
    data = json.loads(sys.stdin.read())
    args = data.get("args") or {}
    hook = args.get("hookContext") or {}
    if hook.get("type") != "Scene.Update.Post" or not hook.get("id"):
        return
    stash = StashInterface(data["server_connection"])
    settings = stash.get_configuration().get("plugins", {}).get("translateRetitle", {})
    if settings.get("disableAutoRetitle"):
        return
    retitle(stash, str(hook["id"]))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.error(f"[TranslateRetitle] {e}")
    print(json.dumps({"output": "ok"}))
