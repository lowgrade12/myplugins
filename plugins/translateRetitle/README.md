# Translate Retitle

Stash plugin for JAV scenes with **Title**, **Details**, and **Code** fields. It runs automatically after a JAVStash match, and from buttons on edit forms and scene lists.

## What it does

When you click **Translate + Retitle**, it:

1. Reads current Title, Details, and Code values
2. Builds details as:
   - Title
   - blank line
   - existing details (if Details is empty, just the title)
3. Translates that text to English
4. Replaces Details with the translated result
5. Replaces Title with Code
6. Adds the **JAV** tag to the Tags field

## Notes

- **Automatic:** after any scene update (Identify included), a scene that has a JAVStash stash ID, a code, and a title that still contains Japanese text gets the same workflow and is saved directly. Titles without Japanese text are left alone, so a title you set yourself isn't overwritten. If translation fails, the original text is kept in Details and the title still becomes the code. Turn it off with the **Disable automatic retitle** setting.
- The edit-form button does **not** auto-save; review the result and save in Stash as normal.
- The button is injected near the edit fields instead of the native save actions.
- On scene list pages, a **Translate Selected Scenes** button appears in the bottom-right once scene selection checkboxes are available.
- The bulk button stays disabled until at least one scene is selected.
- The bulk workflow saves directly and adds the **JAV** tag alongside each scene's existing tags.
- Translation uses `https://translate.googleapis.com/translate_a/single`.
