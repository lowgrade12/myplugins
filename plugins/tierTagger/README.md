# Tier Tagger

Bulk placement for [Tier Maker](https://github.com/UnauthorizedWorks/stash-plugins),
which only places one item at a time. Tag scenes, performers or studios with a tier,
run a task, and they are added to that tier.

Needs Tier Maker installed and enabled (written against 0.2.0-beta.1), and
`stashapp-tools` for Python.

## Use

1. Run **Create tier tags** once. It makes one tag per tier: `Tier S`, `Tier A`, and so on.
   Run it again if you rename or add tiers.
2. In Stash, select items, choose Edit, and add one of the tags.
3. Optional: run **Preview tier placements** and read the log.
4. Run **Place tagged items**. Reload any open Tier Maker page afterwards.

Items go to the bottom of the tier, in ID order, and lose the tag once they are placed.

| Item | What happens |
|---|---|
| Already in the tagged tier | Position kept, tag removed |
| Already in a different tier | Left alone and keeps its tag, unless **Move items that already have a tier** is on |
| Has two or more tier tags | Skipped, listed in the log |
| Tag matches no tier on that board | Skipped, listed in the log |

If a run stops partway, run it again; it carries on with whatever is still tagged.

## Ratings

Stash ratings are not changed. Restash reads the tiers directly at its next run. To
write ratings from tiers, use **Review ratings** in Tier Maker.

## Undo

Tier Maker's own Undo reaches back 60 moves. For anything larger, each run that places
items first saves a copy of Tier Maker's data in this plugin's `backups` folder (the
latest 10 are kept). To go back:

1. Stop Stash.
2. In `stash-tier-maker/data`, move `tier-maker.sqlite3` and any `-wal` and `-shm`
   files next to it somewhere else.
3. Copy the backup there as `tier-maker.sqlite3`, then start Stash.

This also undoes anything else you changed in Tier Maker since that backup.
