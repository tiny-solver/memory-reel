# Memory Reel

**Find photos across years and turn the ones you choose into a short video.**

Memory Reel finds photos on a NAS, in folders on your computer, or in Google Drive. Use Synology Photos people albums to find pictures of your children across different years.

[Creation demo](https://memory-reel.tinysolver.me/demo) · [Sharing demo](https://memory-reel.tinysolver.me/demo/share) · [Made by Tinysolver](https://tinysolver.me/)

## Try it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) or a Python 3.10+ environment, and FFmpeg with H.264 encoding on your PATH.

```sh
uvx --from git+https://github.com/tiny-solver/memory-reel.git memory-reel demo ./memory-demo
```

Open `memory-demo/memory-reel-demo.mp4`. The demo generates sample pictures, then finds the original of a smaller copy. It saves a contact sheet, an image containing the photo previews, and an MP4.

## Browse Synology Photos people albums

Find pictures of a child across years using the **People** albums in Synology Photos. Install Memory Reel by following [Use your photos](#use-your-photos). The commands fetch previews for review and make a 4K MP4 from the originals you select.

Mount your personal `Photos` folder in Finder or your file manager. Pass that folder as `--root`. For the Shared Space, use `--space shared` and mount the shared `photo` folder. Use an account on DiskStation Manager (DSM), the Synology NAS operating system. The commands prompt for your password and, if DSM requests it, your two-step verification code. They use the [DSM Web API for sign-in](https://global.download.synology.com/download/Document/Software/DeveloperGuide/Os/DSM/All/enu/DSM_Login_Web_API_Guide_enu.pdf) and the People endpoints provided by Synology Photos. The integration targets DSM 7 with Synology Photos 1.9.

```sh
memory-reel synology albums --server https://nas.example:5001 --user my-account

memory-reel synology find --server https://nas.example:5001 --user my-account \
  --root "/Volumes/Family/Photos" --album 42 --album 81 \
  --per-year 6 --omit "제주" --out growing-up-review

# Open growing-up-review/candidates-01.jpg and any later sheets first.
memory-reel synology render growing-up-review/candidates.plan.json \
  --ids S001 S004 S009 --title "Growing up" --audio ./upbeat.m4a \
  --out growing-up-4k.mp4 --plan-out growing-up.plan.json
```

- Take the album IDs from `synology albums`. Give multiple IDs to search for siblings in one pass. You can also give multiple IDs when Photos split one child into separate albums at different ages. `--per-year 6` spreads up to six candidates across different days in each year. Omit it to review every candidate. Use `--after` or `--before` to narrow the date range.
- A plan file (`*.plan.json`) lists photo IDs, paths, and dates. Use `--exclude-plan` to skip originals listed in an earlier plan. `--omit` checks folder and file names and the location text available from Photos. Open the sheets to verify people, locations and repeated frames before picking.
- The sheets use dates from Photos. Those dates can reflect an import or backup. Rendering reads the chosen originals for their capture dates and times and sorts the shots again. A date taken from a file path or Synology’s timeline gets a `~` mark. Use `--append-plan` to add the approved shots to a previous plan. Use `--audio` to add a local music file.
- Use a trusted DSM HTTPS certificate. For a private certificate authority, pass `--ca-file /path/to/ca.pem`. A script can supply the password with `--password-stdin` and a verification code on the next line with `--otp-stdin`. Each command signs out of DSM when it finishes. Previews, plans, and MP4 files are saved to your computer.

## Use your photos

Install the CLI for repeated use with `uv tool install git+https://github.com/tiny-solver/memory-reel.git` or use `python -m pip install .` in a virtual environment from a checkout.

```sh
memory-reel index "/Volumes/Family/Photos" "$HOME/Pictures/Albums"
memory-reel find "$HOME/Desktop/reference.jpg"
memory-reel sample --reference "$HOME/Desktop/reference.jpg" --window-days 1 --count 18 \
  --title "우리의 타임캡슐" --out memories.plan.json
memory-reel sheet memories.plan.json --out contact-sheet.jpg
memory-reel render memories.plan.json --out time-capsule.mp4
```

- **Mounted NAS and local folders.** Give `index` one or more directories, including a share already connected in Finder or your file manager. Re-running it inspects changed photos and removes entries for files no longer present in a successfully scanned source. For a large Synology library, add `--synology-cache` to reuse existing previews when both a preview and a date in the path are available. Those entries use the path date until you re-index without that flag.
- **Google Drive.** Index a folder synced by Google Drive for desktop. Alternatively, configure [rclone's Google Drive backend](https://rclone.org/drive/) with a read-only OAuth scope and run `memory-reel import-drive "gdrive:Family/Photos"`. That copies supported photos into a local cache. Subsequent imports skip unchanged files and retain previously downloaded files.
- **Find a date or folder.** Run `sample --after 2024-01-01 --before 2024-12-31 --query "여행" --out trip.plan.json`. `--omit` excludes a folder or filename substring. Use it again to exclude another.
- **Pick the exact shots.** Open the contact sheet yourself or with an AI agent. Use `sample --ids` with the photo IDs in the order you want them. Use `--cover ID` to choose the title-card image. Use `render --audio ./music.m4a` for a track you have permission to use.

- **Build an album you can retrieve again.** After reviewing the pictures, run `memory-reel tag "friends" FIRST_ID SECOND_ID` to save that selection locally. Later, `sample --tag "friends" --out friends.plan.json` recalls it. Repeat the tag command as you confirm photographs from more dates.

## Tidy a photo library

Sort a photo library into date folders without deleting anything. Duplicate copies move to a separate folder, and originals go into `YEAR/YEAR-MONTH` folders by the [photo library rules](docs/photo-rules.md).

```sh
memory-reel tidy plan "/Volumes/Family/Photos" --quarantine "/Volumes/Family/quarantine" \
  --out tidy.plan.json --sheet tidy-review.jpg
memory-reel tidy apply tidy.plan.json
memory-reel tidy undo "/Volumes/Family/quarantine/정리-2026-12-02/manifest-20261202T101500.jsonl"
```

- **`plan` moves nothing.** It writes counts per action and a preview sheet of duplicate groups. Check them before you run `apply`. `--quarantine` is the folder that receives duplicate copies. Put it on the same disk as the library, outside the library itself.
- **Duplicates.** Files with identical contents, and recompressed or resized copies of the same shot, go to the quarantine. The copy with the most pixels stays. Rotated copies and groups with different capture times are listed in the plan's `review` list and shown first on the preview sheet. Each file in those groups still moves into its date folder. Open the preview sheet, choose the copy to keep, and move the others to the quarantine yourself.
- **Dates.** The date comes from the capture time stored in the photo (EXIF) or video, the `.json` file included when you export photos from Google (Google Takeout), the file name, or the old folder name, in that order. Files without a date go to `날짜확인/` ("check date") at the top of the library, keeping their old path, such as `날짜확인/Downloads/photo.jpg`. Small files that belong to a photo, such as edit records and the short video of a Live Photo, move with it.
- **Undo.** `apply` writes a manifest, a list of every file it moved, and `undo` reads it to put the files back. When an old folder disappears, its name is saved in `folder-tags-*.json` next to the manifest, so that you can turn it into an album or a tag.

## Find the same people across different days

People search is an opt-in local feature. Install its dependencies, then download the pinned detector and recognition models once.

```sh
uv tool install "memory-reel[people] @ git+https://github.com/tiny-solver/memory-reel.git"
memory-reel people setup
memory-reel people reference reference.jpg --out numbered-faces.jpg
memory-reel people index "/Volumes/Family/Photos" "$HOME/Pictures/Albums" --progress
memory-reel people find reference.jpg --face 1 --face 2 --omit "Excluded trip" \
  --limit 60 --out matches.plan.json
memory-reel sheet matches.plan.json --out matches.jpg
memory-reel people pick matches.plan.json --ids FIRST_ID SECOND_ID \
  --title "Time together" --out together.plan.json
memory-reel render together.plan.json --out together.mp4
```

Choose the face numbers from the annotated reference. Matching any selected face is the default. Use `--require 2` to look for both people in the same photo, or `--limit 0` for all results above the threshold. The shortlist includes similarity scores and provisional dates. Check the photos together, then `people pick` rereads their original metadata and orders the confirmed selection by capture time.

The index stores local numerical face embeddings. Use `--synology-cache` to reuse Synology previews. Use `--archive -` to read a tar archive of previews from standard input. Archive paths should match the original photos’ paths relative to the source folder. Identical, unchanged files skip the face models on the next run. Smaller faces, occlusion, age differences, and near-duplicates can affect results, so treat the scores as a shortlist for review. Keep the face index and its photo manifests on your own computer.

The detector is [YuNet (MIT)](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet), and the recognizer is [SFace (Apache 2.0)](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface). Both run through [OpenCV](https://docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html).

## Work with an agent

Give your agent a folder and a goal, for example:

> Index my mounted photo share at `/Volumes/Family/Photos`. Use the attached picture to find the day these photos were taken. Show me the candidates, then make a 45-second video from the pictures I pick.

See [agent instructions](AGENTS.md) for the commands, review step, and how to work with local photo data.

The [showcase](https://memory-reel.tinysolver.me/demo#on-your-computer) has a ready-to-copy prompt. Use an agent that can run commands on your computer and access the folders you select. Ask it to keep the same local catalog so future scans can pick up changes. Name reviewed groups such as “our family” or “friends' family” and reuse them in later albums. The current index scans photos and the renderer produces MP4. Video-file indexing and phone workflows are areas for contributors to extend.

## Share a finished reel privately

Share the finished MP4 after review. Keep the photo library and indexes on your own computer.

1. For a password-encrypted download, install [age](https://github.com/FiloSottile/age) on your computer. Run `age --passphrase --output album.mp4.age album.mp4`. Set the passphrase in the terminal and send it by a separate channel. The recipient can run `age --decrypt --output album.mp4 album.mp4.age`.
2. Upload `album.mp4.age` to a file-sharing service you control. Restrict the link to the intended recipients and set an expiration if the service supports it. Test the link with the intended permissions before sending it.
3. Send only the download link and decryption instructions. For automated email, verify a sender domain, create a sending-only key and set it on the computer running the sender. Check the message and recipient before sending. [Resend email setup](https://resend.com/docs/send-with-nodejs) · [Resend free limits](https://resend.com/pricing)


## Under the hood

| Piece | Technology and behavior |
| --- | --- |
| Sources | Filesystem paths for SMB, USB, and synced folders. Optional rclone for Drive. |
| Index | [SQLite](https://sqlite.org/) stores paths, date evidence, image sizes, and small fingerprints. Keep the database on the computer. |
| Dates | EXIF first, then a date in the path, then modification time. The plan records the date source. The video marks inferred dates with `~`. |
| Reference and sampling | A 256-bit image difference hash and grayscale comparison find near-identical pictures. Sampling spans different dates and removes matching fingerprints. A contact sheet lets you confirm which people and moments belong. |
| Video | [Pillow and pillow-heif](https://pillow-heif.readthedocs.io/en/latest/pillow-plugin.html) read photos. [FFmpeg](https://ffmpeg.org/documentation.html) encodes the scenes as an H.264 MP4. |

`find` locates the same scene. `people find` lets you choose the people in a reference photo and discover candidates from other dates.

The tool processes photos on the computer. The index is local and source images are read-only. Plans and sheets can contain private locations or images, so keep them out of published examples. An AI agent's own data handling depends on how you run that agent.

MIT licensed. Made by **[TinySolver (타이니솔버)](https://github.com/tiny-solver)**.

## Local studio

Make a photo reel from a browser on your computer. Run `memory-reel studio` and
open `http://127.0.0.1:8765`. The sample library includes nine generated photos
of a fictional family and a draft you can render. Install FFmpeg before you
create an MP4.

Use **폴더 연결** to read a mounted NAS directory, a synced Drive folder, or a
local photo folder. The studio records the photo list in the same SQLite
catalog used by the CLI. Select **변경된 사진 확인** to refresh that list when
photos change. Browse by year or by tags you add to selected photos.

Add photos to a draft with the **+** buttons. **앨범 영상 만들기** reads the
originals and places the shots in capture order. Choose up to 4K and enter a
local music file path to add a soundtrack. MP4s are saved in `studio-reels`
next to the catalog database.

For face search, install the `.[people]` dependency group and run
`memory-reel people setup`. Turn on **인물 검색 인덱스도 만들기** when you add a
folder. You can also pass `--people-db /path/to/faces.sqlite3` to reuse an index
built with `memory-reel people index`. Open a photo and choose **이 사진으로
인물 검색**. Add up to three reference faces of the same person, search, then
review the photos before adding any to the draft.

For non-commercial research, the optional `.[research]` dependency group
supports a second model combination. Start the studio with
`--research-models ~/.insightface/models/buffalo_l` and your existing model
files. SCRFD locates faces and ArcFace compares them. This mode keeps its
face index separate. [InsightFace model terms](https://github.com/deepinsight/insightface/blob/master/model_zoo/README.md).

## Use an iPad or phone as a picture frame

Run `memory-reel frame` to open a photo-and-video slideshow on your computer with generated sample media. To open it on an iPad, iPhone, or other tablet, connect both devices to the same trusted Wi-Fi and use the computer's private Wi-Fi IPv4 address. For example:

```sh
memory-reel frame --listen "YOUR_WIFI_IPV4" --folder "$HOME/Pictures/Frame Album"
```

Replace the example address with your computer's Wi-Fi address. Open the pairing link printed by the command in Safari or another browser, then tap **액자 시작** (Start frame). Photos and videos repeat. Tap the picture to show the controls. Tap **소리 켜기** (Turn on sound) to hear a video's original audio. Video formats depend on the browser. H.264 MP4 works across common browsers. `--photo-seconds` sets how long each photo stays on screen. On a device left on display, set its auto-lock to suit your use.

Add `--music /path/to/background.m4a` (or an MP3) and tap **소리와 함께 액자 시작** (Start with sound). The music loops across photos. The frame switches to the video's own audio during videos and resumes the photo music where it left off. This switches playback at viewing time and keeps the files as they are. If a browser asks for another gesture after a source change, tap **재생하기** (Play).

The top bar shows when the current photo or video will end and pauses with playback. Tap the picture to show the controls, then choose **기록 남기기** (Leave a note). Add a place, a story, or both. Notes are stored on the computer running the frame and shown on that scene. Use `--notes /path/to/scene-notes.sqlite3` for a specific notes database. Only paired devices can read or edit the records.

Only media directly inside the selected folder is served, in filename order. The frame uses a pairing code over local HTTP. Keep the link within your trusted Wi-Fi and stop the command to close the frame. Restart the command to load changes to the folder or replace its pairing link.
