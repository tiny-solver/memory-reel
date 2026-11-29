"""Build the public demo from the shared studio UI and generated sample photos."""

from argparse import ArgumentParser
from hashlib import sha256
from html import escape
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "memory_reel" / "web"


def build(output, version, stage):
    sample = WEB / "demo"
    photos = json.loads((sample / "manifest.json").read_text(encoding="utf-8"))
    expected = {f"{n:02}.jpg" for n in range(1, 10)}
    if len(photos) != len(expected) or {photo["file"] for photo in photos} != expected:
        raise ValueError("The public demo must use exactly the bundled sample photos.")
    assets = output / "assets"
    assets.mkdir(parents=True, exist_ok=True)

    def asset(name, contents):
        path = Path(name)
        digest = sha256(contents).hexdigest()[:16]
        relative = Path("assets") / f"{path.stem}.{digest}{path.suffix}"
        (output / relative).write_bytes(contents)
        return relative.as_posix()

    for photo in photos:
        filename = photo["file"]
        photo["file"] = asset(filename, (sample / filename).read_bytes())
    sample_video = asset("sample.mp4", (sample / "sample.mp4").read_bytes())
    manifest = asset("manifest.json", json.dumps(photos, ensure_ascii=False).encode())
    recorder = (ROOT / "deploy" / "demo.js").read_text(encoding="utf-8")
    recorder = asset("demo.js", recorder.replace("__DEMO_MANIFEST__", manifest).encode())
    app = asset("app.js", (WEB / "app.js").read_bytes())

    version = escape(version, quote=True)
    shown_version = version if stage == "prod" else f"{version} · {stage}"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="ko">', '<html lang="ko" class="public-demo">')
    html = html.replace("./sample.mp4", "./" + sample_video)
    html = html.replace("<title>Memory Reel · 사진 보관함</title>",
                        "<title>Memory Reel · 공개 체험</title>")
    html = html.replace('<script src="./app.js" defer></script>',
                        f'<meta name="app-version" content="{version}">\n'
                        '  <meta name="description" content="가상 가족 사진을 골라 앨범 영상으로 만드는 Memory Reel 공개 체험.">\n'
                        '  <meta property="og:title" content="Memory Reel · 사진으로 만드는 앨범 영상">\n'
                        '  <meta property="og:description" content="타이니솔버가 만든 오픈소스 사진 정리 도구. 브라우저에서 가상 사진으로 앨범을 만들어 보세요.">\n'
                        '  <meta property="og:url" content="https://memory-reel.tinysolver.me/">\n'
                        f'  <meta property="og:image" content="https://memory-reel.tinysolver.me/{photos[0]["file"]}">\n'
                        f'  <script src="./{recorder}" defer></script>\n'
                        f'  <script src="./{app}" defer></script>')
    html = html.replace('<span id="location">샘플 보관함</span>',
                        '<span id="location">공개 체험</span>')
    html = html.replace('<button class="button line top-connect" data-connect><span aria-hidden="true">+</span> 폴더 연결</button>',
                        '<a class="button line release" href="./notices">새 소식</a>')
    html = html.replace('원본 사진은 연결한 폴더에 있어요.',
                        '가상 사진으로 만든 공개 체험')
    html = html.replace('사람과 날짜로 사진을 찾고,<br>고른 순간을 촬영순으로 이어 보세요.',
                        '샘플 사진을 연도와 태그로 찾고,<br>고른 순간으로 앨범 영상을 만들어 보세요.')
    html = html.replace('<option value="1920">Full HD 1080p</option><option value="3840">4K 2160p</option>', "")
    html = html.replace('</aside>\n    </main>',
                        '</aside>\n    </main>\n'
                        '    <footer class="public-footer">\n'
                        '      <div><b>내 사진으로 만들기</b><p>NAS·Drive 폴더 연결과 인물 검색은 컴퓨터에서 실행하는 Memory Reel에서 사용하세요.</p></div>\n'
                        '      <div class="public-links">\n'
                        '        <a href="https://tinysolver.me/">만든 곳 · 타이니솔버</a>\n'
                        '        <a class="button line" href="https://github.com/tiny-solver/memory-reel#local-studio">설치와 사용법</a>\n'
                        f'        <a href="./notices">{shown_version}</a>\n'
                        '      </div>\n'
                        '    </footer>')
    css = (WEB / "style.css").read_text(encoding="utf-8") + """
.public-demo #nav-library, .public-demo .sidebar-sources, .public-demo [data-connect],
.public-demo #audio-toggle, .public-demo #audio-field { display: none !important; }
.public-demo .nav { grid-template-columns: 1fr; }
.public-demo .public-footer { border-top: 1px solid var(--rule); display: flex; gap: 16px; justify-content: space-between; margin: 0 29px; padding: 19px 0 24px; }
.public-footer p { color: var(--muted); font-size: 13px; margin: 4px 0 0; }
.public-links { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; font-size: 11px; }
.release { flex: 0 0 auto; }
.notice-page { max-width: 650px; padding: 28px 19px; margin: auto; line-height: 1.6; }
.notice-page article { margin-top: 24px; padding-top: 15px; border-top: 1px solid var(--rule); }
@media (max-width: 760px) {
  .public-demo .nav { grid-template-columns: repeat(2,minmax(0,1fr)); }
  .public-demo .public-footer { margin: 0 13px; flex-direction: column; }
}
"""
    styles = asset("style.css", css.encode())
    html = html.replace('href="./style.css"', f'href="./{styles}"')
    (output / "index.html").write_text(html, encoding="utf-8")
    notes = json.loads((ROOT / "notices.json").read_text(encoding="utf-8"))
    entries = "".join(
        f'<article><time>{escape(note["date"])}</time><h2>{escape(note["title"])}</h2>'
        + "".join(f'<p>{escape(item)}</p>' for item in note.get("items", ())) + "</article>"
        for note in notes
    )
    (output / "notices.html").write_text(
        '<!doctype html><html lang="ko"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="app-version" content="{version}"><link rel="stylesheet" href="./{styles}">'
        '<title>새 소식 · Memory Reel</title><main class="notice-page"><a href="./">Memory Reel</a>'
        f'<h1>새 소식</h1><p>지금 버전 {shown_version}</p>{entries}</main></html>',
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--stage", choices=("qa", "prod"), required=True)
    args = parser.parse_args()
    build(args.output, args.version, args.stage)
