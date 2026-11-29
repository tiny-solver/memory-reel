# Memory Reel

**Give your local AI agent one photo. Find the day it came from and make a short video you can watch together.**

메모리 릴은 NAS, 컴퓨터 폴더, Google Drive에 흩어진 사진을 찾아 타임캡슐 영상으로 엮는 로컬 도구입니다. 사진 한 장으로 시작해 후보를 한 화면에서 함께 고르고, 짧은 영상으로 기억을 꺼내 볼 수 있습니다.

[Watch the sample video](https://github.com/tiny-solver/memory-reel/releases/download/v0.1.0/memory-reel-demo.mp4)

## Try it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) or a Python 3.10+ environment, and FFmpeg with H.264 encoding on your PATH.

```sh
uvx --from git+https://github.com/tiny-solver/memory-reel.git memory-reel demo ./memory-demo
```

Open `memory-demo/memory-reel-demo.mp4`. The demo builds its own illustrated sample photos, finds the original of a resized reference, and saves a photo grid and an MP4.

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
- **Pick the exact shots.** Open the contact sheet with your agent. Use `sample --ids` with the photo IDs in the order you want them. Use `--cover ID` to choose the title-card image. Use `render --audio ./music.m4a` for a track you have permission to use.

- **Build an album you can retrieve again.** After reviewing the pictures, run `memory-reel tag "friends" FIRST_ID SECOND_ID` to save that selection locally. Later, `sample --tag "friends" --out friends.plan.json` recalls it. Repeat the tag command as you confirm photographs from more dates.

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

The index stores local numerical face embeddings. It can reuse readable Synology previews with `--synology-cache`, or ingest a relative-path tar stream of previews with `--archive -` when the NAS serves them more efficiently. Identical, unchanged files skip the face models on the next run. Smaller faces, occlusion, age differences, and near-duplicates can affect results, so treat the scores as a shortlist for review. Keep the face index and its photo manifests on your own computer.

The detector is [YuNet (MIT)](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_detection_yunet), and the recognizer is [SFace (Apache 2.0)](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/face_recognition_sface). Both run through [OpenCV](https://docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html).

## Work with an agent

Give your agent a folder and a goal, for example:

> Index my mounted photo share at `/Volumes/Family/Photos`. Use the attached picture to find the day these photos were taken. Show me the candidates, then make a 45-second video from the pictures I pick.

See [agent instructions](AGENTS.md) for the commands, review step, and how to work with local photo data.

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
