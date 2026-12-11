# JAV Performer Names

Performers that Identify creates from JAVStash come in with their Japanese name. This plugin gives them an English name, the way you'd do it by hand.

## What it does

It runs on performers that have a JAVStash stash ID, no StashDB stash ID, and a name containing Japanese text:

1. **Checks StashDB** (through Stash, using its saved StashDB API key), searching by the Japanese name and by any English alias.
   - **Certain match**: the StashDB performer links back to this JAVStash performer, or has the exact Japanese name *and* the same birthdate. The StashDB stash ID is added and StashDB's name is used.
   - **Possible match**: the Japanese name matches but the birthdate doesn't. StashDB isn't linked, and the performer is tagged **JAV Name Review**.
2. **Otherwise uses an English alias** from JAVStash (the first alias in Latin script).
3. **Otherwise translates** the Japanese name with Google Translate, and tags the performer **JAV Name Review**.
4. The Japanese name is kept as an alias.

It changes nothing else, and tags the performer **JAV Name Review** instead of renaming it when:
- the StashDB performer is already linked to another Stash performer (a likely duplicate), or
- another performer already has the English name.

## When it runs

- **Automatically** when a performer is created, for example by Identify. Turn this off with **Disable automatic renaming**.
- **Tasks**: *Dry run on existing performers* logs what would change. *Process existing performers* applies it to every JAVStash performer that still has a Japanese name.

## Notes

- The **JAV Name Review** tag is created the first time it's needed.
- Translation uses `https://translate.googleapis.com/translate_a/single`.
