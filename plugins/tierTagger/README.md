# Tier Tagger

Bulk placement for [Tier Maker](https://github.com/UnauthorizedWorks/stash-plugins),
which only places one item at a time.

Needs Tier Maker installed and enabled (written against 0.2.0-beta.1), Stash 0.32, and
`stashapp-tools` for Python.

## Use

1. On a scene, performer or studio list, select cards. A bar with your tiers appears.
2. Click a tier. The cards are added to the bottom of it, in the order you selected
   them, and are deselected.

Cards already in the tier you clicked keep their position. Cards in a different tier stay
there and stay selected, with a button to move them.

Reload the page to update Tier Maker's badges on the cards and any open tier board.

Nothing is edited in Stash: no tags, no ratings. Other plugins that react to scene,
performer or studio updates therefore don't run. Restash reads the tiers directly at its
next run; to write ratings from tiers, use **Review ratings** in Tier Maker.

## Coming from 1.x

Version 1 used tags named `Tier S`, `Tier A` and so on. They are no longer used and can
be deleted.

## Undo

Tier Maker's own Undo reaches back 60 moves. For anything larger, this plugin copies Tier
Maker's data to its `backups` folder before adding items, at most every 10 minutes, and
keeps the latest 10. To go back:

1. Stop Stash.
2. In `stash-tier-maker/data`, move `tier-maker.sqlite3` and any `-wal` and `-shm`
   files next to it somewhere else.
3. Copy the backup there as `tier-maker.sqlite3`, then start Stash.

This also undoes anything else you changed in Tier Maker since that backup.
