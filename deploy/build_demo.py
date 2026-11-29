"""Build the public demo from the shared studio UI and generated sample photos."""

from argparse import ArgumentParser
from hashlib import sha256
from html import escape
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "memory_reel" / "web"


def workflow_nav(active):
    tabs = []
    for name, title, path in (("create", "제작 데모", "/demo"), ("share", "공유 데모", "/demo/share")):
        current = ' aria-current="page"' if name == active else ""
        tabs.append(f'<a href="{path}"{current}>{title}</a>')
    return (
        '<nav class="workflow-nav" aria-label="Memory Reel 이용 흐름">'
        '<strong>샘플로 만들고 <span aria-hidden="true">→</span><span class="sr-only"> 나서 </span> 공유하기</strong>'
        '<div class="workflow-switch">' + "".join(tabs) + '</div></nav>'
    )


def sidebar_footer(github_icon, tinysolver_icon):
    return (
        '<div class="demo-sidebar-footer">'
        '<span class="demo-sidebar-label">공개 데모</span>'
        '<nav class="demo-sidebar-links" aria-label="프로젝트 링크">'
        '<a href="https://github.com/tiny-solver/memory-reel" aria-label="GitHub 오픈소스" title="GitHub 오픈소스">'
        f'<img src="/{github_icon}" alt="" width="22" height="22"></a>'
        '<a href="https://tinysolver.me/" aria-label="타이니솔버" title="타이니솔버">'
        f'<img src="/{tinysolver_icon}" alt="" width="22" height="22"></a>'
        '</nav></div>'
    )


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
    share_js = asset("share-demo.js", (ROOT / "deploy" / "share_demo.js").read_bytes())
    # Site icons from github.githubassets.com/favicons and tinysolver.me/assets/brand.
    github_icon = asset("github.png", (ROOT / "deploy" / "github.png").read_bytes())
    tinysolver_icon = asset("tinysolver.png", (ROOT / "deploy" / "tinysolver.png").read_bytes())
    footer = sidebar_footer(github_icon, tinysolver_icon)

    version = escape(version, quote=True)
    shown_version = version if stage == "prod" else f"{version} · {stage}"
    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="ko">', '<html lang="ko" class="public-demo">')
    html = html.replace('    <main class="desk">', f'{workflow_nav("create")}\n    <main class="desk">', 1)
    html = html.replace("./sample.mp4", "/" + sample_video)
    html = html.replace('class="wordmark" href="/"', 'class="wordmark" href="/demo"')
    html = html.replace("<title>Memory Reel · 사진 보관함</title>",
                        "<title>Memory Reel · 제작 데모</title>")
    html = html.replace('<script src="./app.js" defer></script>',
                        f'<meta name="app-version" content="{version}">\n'
                        '  <meta name="description" content="사진을 모아 영상으로 만들고, 완성한 영상의 공유를 체험하는 Memory Reel 공개 데모.">\n'
                        '  <meta property="og:title" content="Memory Reel · 사진으로 만드는 앨범 영상">\n'
                        '  <meta property="og:description" content="타이니솔버가 만든 오픈소스 사진 정리 도구. 브라우저에서 가상 사진으로 앨범을 만들어 보세요.">\n'
                        '  <link rel="canonical" href="https://memory-reel.tinysolver.me/demo">\n'
                        '  <meta property="og:url" content="https://memory-reel.tinysolver.me/demo">\n'
                        f'  <meta property="og:image" content="https://memory-reel.tinysolver.me/{photos[0]["file"]}">\n'
                        f'  <script src="/{recorder}" defer></script>\n'
                        f'  <script src="/{app}" defer></script>')
    html = html.replace('<span id="location">샘플 보관함</span>',
                        '<span id="location">공개 체험</span>')
    html = html.replace('<button class="button line top-connect" data-connect><span aria-hidden="true">+</span> 폴더 연결</button>',
                        '<a class="button line release" href="/notices">새 소식</a>')
    footer_start = html.index('    <div class="local">')
    footer_end = html.index('  </aside>', footer_start)
    html = html[:footer_start] + f'    {footer}\n' + html[footer_end:]
    html = html.replace('사람과 날짜로 사진을 찾고,<br>고른 순간을 촬영순으로 이어 보세요.',
                        '내 AI 에이전트에게 맡기면 내 컴퓨터의 사진을 이렇게 정리하고<br>'
                        '앨범 영상으로 만들 수 있어요. 완성한 영상의 공유도 샘플로 체험할 수 있어요.')
    html = html.replace('<option value="1920">Full HD 1080p</option><option value="3840">4K 2160p</option>', "")
    start_local = (ROOT / "deploy" / "start_local.html").read_text(encoding="utf-8")
    html = html.replace('          </div>\n          <span class="hero-caption"',
                        '            <a class="hero-start" href="#on-your-computer">AI로 내 사진 정리하기 <span aria-hidden="true">↘</span></a>\n'
                        '          </div>\n          <span class="hero-caption"')
    html = html.replace('</aside>\n    </main>',
                        '</aside>\n    </main>\n'
                        f'{start_local}'
                        '    <footer class="public-footer">\n'
                        f'        <a href="/notices">{shown_version}</a>\n'
                        '    </footer>')
    css = (WEB / "style.css").read_text(encoding="utf-8") + """
.public-demo #nav-library, .public-demo .sidebar-sources, .public-demo [data-connect],
.public-demo #audio-toggle, .public-demo #audio-field { display: none !important; }
.public-demo .nav { grid-template-columns: 1fr; }
.public-demo .public-footer { border-top: 1px solid var(--rule); margin: 0 29px; padding: 19px 0 24px; font-size: 11px; }
.hero-start { display: inline-block; color: var(--white); margin-top: 13px; font-size: 13px; font-weight: 700; text-underline-offset: .25em; }
.start-local { display: grid; grid-template-columns: 1fr 1fr; gap: 18px 28px; margin: 20px 29px; padding: 24px; border: 1px solid var(--rule); border-radius: 12px; background: var(--white); }
.start-local h2, .start-local h3 { margin: 0 0 10px; }
.start-local h2 { font-size: 23px; }
.start-local h3, .start-prompt label { font-size: 16px; font-weight: 750; }
.start-local p { margin: 0 0 12px; color: var(--ink); line-height: 1.55; }
.start-links { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.start-prompt { min-width: 0; }
.start-prompt textarea { width: 100%; min-height: 136px; margin: 8px 0; resize: vertical; background: var(--paper); color: var(--ink); border: 1px solid var(--rule); border-radius: 7px; padding: 10px; font: inherit; font-size: 13px; line-height: 1.4; }
.start-prompt #copy-agent-status { display: inline; margin-left: 6px; font-size: 13px; }
.start-sharing, .start-source, .start-frame { border-top: 1px solid var(--rule); padding-top: 15px; }
.start-frame { grid-column: 1 / -1; }
.release { flex: 0 0 auto; }
.notice-page { max-width: 650px; padding: 28px 19px; margin: auto; line-height: 1.6; }
.notice-page article { margin-top: 24px; padding-top: 15px; border-top: 1px solid var(--rule); }
@media (max-width: 760px) {
  .public-demo .nav { grid-template-columns: repeat(2,minmax(0,1fr)); }
  .public-demo .public-footer { margin-inline: 13px; }
  .start-local { grid-template-columns: 1fr; margin: 18px 13px; padding: 17px; }
}
"""
    css += (ROOT / "deploy" / "share_demo.css").read_text(encoding="utf-8")
    styles = asset("style.css", css.encode())
    html = html.replace('href="./style.css"', f'href="/{styles}"')
    (output / "index.html").write_text(html, encoding="utf-8")
    share = (ROOT / "deploy" / "share_demo.html").read_text(encoding="utf-8")
    for token, content in {
        "__WORKFLOW_NAV__": workflow_nav("share"),
        "__SIDEBAR_FOOTER__": footer,
        "__SAMPLE_VIDEO__": "/" + sample_video,
        "__SAMPLE_POSTER__": "/" + photos[0]["file"],
        "__STYLES__": "/" + styles,
        "__SCRIPT__": "/" + share_js,
        "__VERSION__": version,
    }.items():
        share = share.replace(token, content)
    (output / "share.html").write_text(share, encoding="utf-8")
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
        '<title>새 소식 · Memory Reel</title><main class="notice-page"><a href="/demo">Memory Reel</a>'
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
