# 보관함 새 색인 만들기

NAS 사진 폴더와 등록한 다른 경로를 색인해 `archive.sqlite3`와 미리보기를 만든다. Studio의 `/library`(타임라인 · 인물 · 장소 · 앨범)가 이것을 읽는다.

| 단계 | 어디서 | 하는 일 |
|---|---|---|
| 1. 사진 | NAS → GPU 머신 | `nas_stream.py`가 사진 원본을 tar로 흘려 보내고, `gpu_index.py`가 EXIF 날짜 · GPS를 읽고 미리보기(480 · 1600px)를 만든다. InsightFace buffalo_l로 얼굴을 찾는다. |
| 2. 동영상 | NAS Studio 컨테이너 | `nas_videos.py`가 ffprobe로 날짜 · 위치를 읽고 대표 장면을 뽑는다(동영상 속 얼굴은 아직 안 찾는다). |
| 3. DB | GPU 머신 | `build_archive.py`가 날짜 · 장소를 고르고 얼굴을 묶는다(Chinese whispers). 옮겨 온 태그 표와 `--people-config` 파일로 이름을 제안하고 인물 그룹을 만든다. |
| 4. 올리기 | NAS | `archive.sqlite3`와 `archive/{thumbs,previews,faces}`를 Studio 데이터 폴더에 둔다. |

```bash
ssh nas 'python3 - /volume1/homes/tinysolver/Photos [DONE_IDS]' < nas_stream.py | ssh gpu 'cd ~/work/photo-index && ./venv/bin/python gpu_index.py out'
docker exec -d <studio> sh -c 'python /data/archive-work/nas_videos.py /Volumes/home/Photos /data/archive'
python build_archive.py --work out --videos videos.jsonl --tags tags-carry.json --people timeline-people.json --people-config people-config.json \
  --geonames geonames --root /Volumes/home/Photos --db archive.sqlite3
```

- **ID**: 파일 크기와 앞뒤 64KiB의 sha256 앞 20자리다. 파일을 옮기거나 이름을 바꿔도 같다.
- **장소**: GeoNames `cities500` · `KR` · `admin1CodesASCII` · `countryInfo`를 내려받아 이 머신 안에서 찾는다. 사진 좌표는 밖으로 보내지 않는다.
- **인물 설정**: `people-config.json`은 `{"aliases": {"태그": "이름"}, "groups": {"그룹": ["이름"]}}` 모양이다. 실제 이름이 들어가므로 git에 넣지 않고 Studio 데이터 폴더에 둔다.
- **얼굴 모델**: buffalo_l 가중치는 비상업 연구용 라이선스다. 혼자 보는 보관함에서만 쓴다.
- **다시 만들 때**: `--keep-from 옛-archive.sqlite3`를 주면 화면에서 붙인 이름 · 확인 · 숨김 · 생일 · 합치기 · 그룹을 얼굴 ID로 새 DB에 잇는다. 옛 DB는 새 DB와 다른 파일이어야 한다.
- **지운 사진**: 다시 만들 때 Studio 데이터 폴더의 `trash.sqlite3`를 `--trash`로 준다. 휴지통에 있거나 영구 삭제한 것은 새 색인에 넣지 않는다.

## 사진 경로 더하기

사진이 있는 곳은 경로로만 받는다. Google Drive · iCloud · 내 컴퓨터 사진을 그 경로에 가져다 두는 방법(동기화 · 내보내기 · 복사)은 쓰는 사람이 정한다.

- 기본 경로는 `--root`(NAS `Photos`)다. 그 밖의 경로는 키를 하나 정해 `--source KEY=이름=Studio 컨테이너 안 경로`로 준다. 키는 영문 소문자 · 숫자 · `-`.
- 그 경로를 읽을 때 `nas_stream.py`와 `nas_videos.py`의 마지막 인자로 같은 키를 준다. 그러면 자료의 `rel`이 `@KEY/…`로 시작한다.
- 같은 파일이 기본 경로에도 있으면 기본 경로 쪽을 쓴다.
- 기본 경로 밖의 사진은 읽기만 한다. Studio의 '지울 사진'에 담을 수 없다.
- 다시 만들 때 예전 색인의 얼굴은 예전 인물에 그대로 남는다(예전 인물 하나 = 새 인물 하나). 다른 경로에서 온 새 얼굴은 이미 있는 인물에 넣지 않고 '인물 N'으로 따로 둔다 — 아이 얼굴은 점수만으로 잘 갈리지 않는다.
- GPU 작업 폴더는 한 번 읽은 파일을 다 기억한다. 올린 뒤 `drop_missing.py`로 원본이 없어진 항목(중복 정리 · 휴지통)을 뺀다: `docker exec -i <studio> python - /data/archive.sqlite3 --apply < drop_missing.py`

```bash
ssh nas 'python3 - "/volume1/homes/tinysolver/보관/키즈노트-앨범-원본" /tmp/done.txt kidsnote' < nas_stream.py | ./venv/bin/python gpu_index.py out
docker exec <studio> python /data/archive-work/nas_videos.py "/Volumes/nas-home/보관/키즈노트-앨범-원본" /data/archive kidsnote
python build_archive.py ... --source "kidsnote=키즈노트=/Volumes/nas-home/보관/키즈노트-앨범-원본" --keep-from live.sqlite3 --trash trash.sqlite3
```
