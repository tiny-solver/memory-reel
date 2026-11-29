const byId = (id) => document.getElementById(id);
const stage = byId("stage");
const controls = byId("controls");
let items = [];
let seconds;
let index = 0;
let slideshowTimer;
let controlsTimer;
let playing = false;
let sound = false;
let failures = 0;

function message(text) {
  byId("status").textContent = text;
  byId("status").hidden = !text;
}

async function pair(code) {
  const response = await fetch("./pair", {method: "POST", body: code});
  return response.ok;
}

async function connect(code) {
  try {
    if (code && !await pair(code)) throw new Error("연결 코드가 맞는지 확인해 주세요.");
    const response = await fetch("./playlist");
    if (!response.ok) throw new Error("컴퓨터에 표시되는 연결 주소를 열거나 코드를 입력하세요.");
    ({items, seconds} = await response.json());
    byId("pair").hidden = true;
    byId("start").hidden = false;
    byId("setup-status").textContent = `${items.length}개 항목이 준비됐어요.`;
    byId("code").value = "";
  } catch (error) {
    byId("setup-status").textContent = error.message;
    byId("pair").hidden = false;
  }
}

function playCurrent() {
  const media = stage.firstElementChild;
  clearTimeout(slideshowTimer);
  if (!playing || !media) return;
  if (media.tagName === "VIDEO") {
    media.play().catch((error) => {
      if (!media.isConnected || error.name === "AbortError") return;
      if (error.name === "NotSupportedError") {
        skipUnavailable(media);
        return;
      }
      setPlaying(false);
      message("재생 버튼을 눌러 영상을 시작하세요.");
    });
  } else if (media.complete && media.naturalWidth) {
    slideshowTimer = setTimeout(() => show(index + 1), seconds * 1000);
  }
}

function skipUnavailable(media) {
  if (!media.isConnected) return;
  if (++failures >= items.length) {
    setPlaying(false);
    message("표시할 수 있는 항목이 없어요. 컴퓨터에서 앨범 폴더를 확인해 주세요.");
    return;
  }
  show(index + 1);
}

function show(value) {
  index = (value + items.length) % items.length;
  const item = items[index];
  const media = document.createElement(item.video ? "video" : "img");
  if (item.video) {
    media.playsInline = true;
    media.defaultMuted = !sound;
    media.muted = !sound;
    media.preload = "auto";
    media.setAttribute("aria-label", "앨범 영상");
    media.addEventListener("playing", () => { if (media.isConnected) failures = 0; });
    media.addEventListener("ended", () => { if (media.isConnected && playing) show(index + 1); });
  } else {
    media.alt = "앨범 사진";
    media.addEventListener("load", () => {
      if (!media.isConnected) return;
      failures = 0;
      playCurrent();
    });
  }
  media.addEventListener("error", () => skipUnavailable(media), {once: true});
  stage.firstElementChild?.pause?.();
  stage.replaceChildren(media);
  media.src = item.url;
  byId("position").value = `${index + 1} / ${items.length}`;
  playCurrent();
}

function revealControls() {
  clearTimeout(controlsTimer);
  controls.hidden = false;
  if (playing) controlsTimer = setTimeout(() => { controls.hidden = true; }, 4500);
}

function setPlaying(value) {
  playing = value;
  byId("toggle").textContent = playing ? "일시 정지" : "재생";
  if (!playing) stage.firstElementChild?.pause?.();
  else message("");
  playCurrent();
  revealControls();
}

function move(step) {
  failures = 0;
  message("");
  show(index + step);
  revealControls();
}

byId("pair").addEventListener("submit", (event) => {
  event.preventDefault();
  connect(byId("code").value.trim());
});
byId("start").addEventListener("click", () => {
  byId("setup").hidden = true;
  stage.hidden = false;
  setPlaying(true);
  show(0);
});
stage.addEventListener("click", revealControls);
controls.addEventListener("focusin", () => clearTimeout(controlsTimer));
byId("toggle").addEventListener("click", () => setPlaying(!playing));
byId("previous").addEventListener("click", () => move(-1));
byId("next").addEventListener("click", () => move(1));
byId("sound").addEventListener("click", () => {
  sound = !sound;
  const video = stage.querySelector("video");
  if (video) video.muted = !sound;
  byId("sound").textContent = sound ? "소리 끄기" : "소리 켜기";
  byId("sound").setAttribute("aria-pressed", String(sound));
  if (playing) playCurrent();
  revealControls();
});
if (document.fullscreenEnabled) {
  byId("fullscreen").hidden = false;
  byId("fullscreen").addEventListener("click", async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await byId("screen").requestFullscreen();
    } catch {
      message("이 브라우저에서는 전체 화면을 열 수 없어요.");
    }
  });
}
document.addEventListener("keydown", (event) => {
  if (stage.hidden) return;
  if (event.key === "ArrowLeft") move(-1);
  if (event.key === "ArrowRight") move(1);
});

const code = location.hash.slice(1);
if (code) history.replaceState(null, "", location.pathname);
connect(code);
