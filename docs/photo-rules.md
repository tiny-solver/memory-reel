# Photo library rules

**Keep one dated copy of every original, move instead of deleting, and group trips, events, and people with albums and tags rather than folders.**

Read these rules before you let an AI agent or a script move, remove, or rename anything in your photo library. Indexes only read the originals, so you can rebuild them at any time. These rules cover changes to the library itself.

`<root>` is the photo folder, such as a NAS `Photos` share. `<quarantine>` is a folder outside `<root>` on the same disk. Folder names in this page are defaults you can change in your own settings.

## Originals

<a id="one-original"></a>
**One original, in date folders.** Keep each original once, at `<root>/YYYY/YYYY-MM/`. Don't add parallel folder trees by trip or person. Albums and tags do that job ([Groups and albums](#groups-and-albums)).

<a id="date-evidence"></a>
**Date evidence, in order.** Use the first date found in this list, and record which one was used:

1. The capture time stored inside the photo file (EXIF `DateTimeOriginal`, with `SubSecTimeOriginal` for fractions of a second).
2. Video capture time (`Keys:CreationDate`, or QuickTime `CreateDate`). QuickTime `CreateDate` is in UTC (Coordinated Universal Time), so convert it to the library owner's time zone.
3. Google Takeout metadata (`photoTakenTime` in the `.json` next to the file).
4. A date in the file name.
5. A date in the old folder name, such as `2024.12.28.Jeju`.

Ignore camera clock defaults from January 1–2 of 2000–2002. If nothing gives a date, move the file to `<root>/날짜확인/<old top folder>/` (Korean for "check date"). A person can date it later.

<a id="sidecars-follow"></a>
**Sidecars move with their photo.** Sidecars are the small files that belong to a photo: the `.json` with photo details from a Google Takeout export, the `.aae` file where Apple Photos records edits, and the short video of a Live Photo. They go wherever the main file goes.

<a id="name-collision"></a>
**Same name at the destination.** If the file size and the first and last megabyte both match, treat the file as a duplicate and move it to the quarantine, the holding folder described in [Safety](#safety). Otherwise add `_2`, `_3`, and so on to the new name.

## Safety

<a id="never-delete"></a>
**Never delete.** Move anything you take out of the library to `<quarantine>/정리-YYYY-MM-DD/` (Korean for "cleanup"), keeping its original relative path. Files in the quarantine stay there until the owner decides to delete them for good. The studio's trash view follows the same steps: the owner picks items, they move to the quarantine, and only the owner's separate confirmation deletes them, after seven days. The studio itself only reads the photos. A separate mover process, reachable only through a Unix socket, is the one that moves, restores, and deletes.

<a id="manifest-undo"></a>
**Every move writes a manifest line.** Append one JSON line per move to a `manifest-*.jsonl` in the quarantine folder, with `from`, `to`, and `reason`. Each run writes its own manifest. Undo reads manifests from newest to oldest, and the lines in each manifest from last to first, so a file moved twice returns to where it started.

<a id="plan-then-apply"></a>
**Plan first, then apply.** A run first writes a plan, counts per action (move, quarantine, review), and a contact sheet, a grid of small previews from each action. Files move only after a person reviews them and the command runs again with `--apply`.

<a id="lossless-fix"></a>
**Fix orientation without re-encoding.** Change only the EXIF `Orientation` tag, the value that tells apps which way to display the photo. Don't rotate and save the pixels again. Copy the original to the quarantine first, under `방향고침-원본/` (Korean for "originals before orientation fix").

## Duplicates

<a id="dup-kinds"></a>
**Three kinds of duplicate.** A duplicate is one of these:

- a byte-identical copy;
- the same picture with different bytes, such as recompressed or resized;
- the same picture rotated by 90, 180, or 270 degrees.

Burst shots, edits, and crops are different pictures. Show them to a person instead of removing them.

<a id="keep-best"></a>
**Which copy stays.** Keep the copy that displays upright with the most pixels. On a tie, keep the larger file, then the earlier capture time.

<a id="upright-check"></a>
**Upright check.** When copies in a group are rotated, ask a vision model twice which way is up. Shuffle the panel order each time, and act only when both answers agree.

<a id="human-review"></a>
**People decide the unclear groups.** Don't move a group automatically when the upright answers disagree or its capture times differ. List it for review.

## Groups and albums

<a id="groups-not-folders"></a>
**Albums, not folders.** Use albums and tags for trips, events, and people. When a reorganization removes an old folder, keep its name as a tag on the files that were in it.

<a id="album-name"></a>
**Album names:** `YYYY.MM.DD place or event · person`, for example `2024.05.03 Jeju · Mina`.

- The date is the start of the album. Drop the earliest and latest 5% of capture times first, so that a few misdated photos don't move it.
- If the album spans more than 31 days, add the end date: `2021.10.08~2024.10.04 Garden`.
- Add `(고른 사진)` (Korean for "selected") to an album that holds a hand-picked subset of another album.
- Use one first name per person, the same in every album.

<a id="album-reuse"></a>
**Reuse existing albums.** If an album with exactly the same photos exists, don't create another one. Leave albums that people curated by hand unchanged, and make a separate full album beside them.

<a id="rename-log"></a>
**Rename log.** Before renaming albums, save the old names, so that you can restore them.

## Indexes

<a id="index-readonly"></a>
**Indexes are read-only and rebuildable.** An index only reads `<root>`. Keep index databases outside `<root>`, and expect to delete and rebuild them.

<a id="private-stays-local"></a>
**Private data stays local.** People's names, album lists, and library paths belong in each person's own settings. Never put them in this repository, its examples, or published screenshots.
