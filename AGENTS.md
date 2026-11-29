# Make a time capsule with Memory Reel

1. Read the person's request and the local sources they point to. Choose a database on this computer. Use `memory-reel --db /path/to/catalog.sqlite3 index /photo/folder` for each source or index all folders in one invocation. For Drive, use an existing synced folder or ask for the name of a configured read-only rclone remote.
2. Locate the starting point. With an attached picture, run `find` and inspect the top match. Similar scores can be adjacent frames. `sample --reference IMAGE --window-days 1 --out draft.plan.json` uses the best confident match to establish a date range. Dates, path queries, and exclusions also work without a reference.
3. For people across dates, number the reference faces with `people reference`, select the intended people, build the local face index with `people index`, and use `people find --face N --out matches.plan.json`. Use `people pick` to re-read original capture times after reviewing the matches.
4. Generate a contact sheet before the final render. Use the user's description and selected IDs to choose the pictured people and remove unrelated or repeated shots. If the group is ambiguous, ask about a specific photo or date. Use `tag NAME ID …` for a group the user has confirmed so that it can be recalled with `sample --tag NAME` later.
5. Create the final plan from confirmed IDs in viewing order. Run `render` to make the MP4 and play or decode the result. Return local file links. Share a photo, sheet, or video externally only when the user asks to share that specific material.

The CLI emits JSON for successful commands. `id` is stable for a file at the same path. `path` is a local absolute path. `date_source` is one of `exif`, `path`, or `mtime`. Use the manifest as working data and keep it local.
