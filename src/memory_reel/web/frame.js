const byId = (id) => document.getElementById(id);
const stage = byId("stage");
const controls = byId("controls");
const player = byId("player");
const picture = byId("picture");
let items = [];
let seconds;
let music;
let musicPosition = 0;
let source;
let index = 0;
let slideshowTimer;
let controlsTimer;
let playing = false;
let sound = false;
let blocked = false;
let failures = 0;

function message(text, retry = false) {
  byId("status-text").textContent = text;
  byId("status").hidden = !text;
  byId("retry-play").hidden = !retry;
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
    ({items, seconds, music} = await response.json());
    byId("pair").hidden = true;
    byId("start").hidden = false;
    if (music) byId("start").textContent = "소리와 함께 액자 시작";
    byId("setup-status").textContent = `${items.length}개 항목이 준비됐어요.`;
    byId("code").value = "";
  } catch (error) {
    byId("setup-status").textContent = error.message;
    byId("pair").hidden = false;
  }
}

function useSource(kind, path) {
  const url = path && new URL(path, location.href).href;
  if (source?.url === url && source?.kind === kind) return;
  if (source?.kind === "music" && player.readyState) musicPosition = player.currentTime;
  player.pause();
  source = url ? {kind, url} : undefined;
  if (blocked) message("");
  blocked = false;
  player.loop = kind === "music";
  if (url) player.src = url;
  else if (player.hasAttribute("src")) {
    player.removeAttribute("src");
    player.load();
  }
}

function requestPlayback() {
  player.muted = !sound;
  if (!source || !playing || (source.kind === "music" && !sound)) {
    player.pause();
    return;
  }
  if (blocked || !player.paused) return;
  const requested = source;
  player.play().then(() => {
    if (source === requested && playing) message("");
  }).catch((error) => {
    if (source !== requested || !playing || error.name === "AbortError") return;
    if (error.name === "NotSupportedError") {
      handleMediaError();
      return;
    }
    blocked = true;
    message(requested.kind === "music" ? "사진 배경음악을 시작하려면 눌러 주세요." :
      "영상 재생을 시작하려면 눌러 주세요.", true);
  });
}

function schedulePhoto() {
  clearTimeout(slideshowTimer);
  const image = picture.firstElementChild;
  if (playing && !picture.hidden && image?.complete && image.naturalWidth) {
    slideshowTimer = setTimeout(() => show(index + 1), seconds * 1000);
  }
}

function skipUnavailable() {
  if (++failures >= items.length) {
    setPlaying(false);
    message("표시할 수 있는 항목이 없어요. 컴퓨터에서 앨범 폴더를 확인해 주세요.");
    return;
  }
  show(index + 1);
}

function handleMediaError() {
  if (source?.kind === "video") skipUnavailable();
  else if (source?.kind === "music") {
    music = undefined;
    useSource();
    message("배경음악 파일을 재생하지 못했어요.");
  }
}

function show(value) {
  clearTimeout(slideshowTimer);
  index = (value + items.length) % items.length;
  const item = items[index];
  if (item.video) {
    picture.replaceChildren();
    picture.hidden = true;
    useSource("video", item.url);
  } else {
    const image = document.createElement("img");
    image.alt = "앨범 사진";
    image.addEventListener("load", () => {
      if (picture.firstElementChild !== image) return;
      failures = 0;
      schedulePhoto();
    });
    image.addEventListener("error", () => {
      if (picture.firstElementChild === image) skipUnavailable();
    }, {once: true});
    picture.hidden = false;
    picture.replaceChildren(image);
    image.src = item.url;
    useSource("music", music);
    schedulePhoto();
  }
  byId("position").value = `${index + 1} / ${items.length}`;
  requestPlayback();
}

player.addEventListener("loadedmetadata", () => {
  if (source?.kind === "music" && musicPosition > 0 && player.currentSrc === source.url && player.duration > 0) {
    player.currentTime = musicPosition % player.duration;
  }
});
player.addEventListener("playing", () => { if (source?.kind === "video") failures = 0; });
player.addEventListener("ended", () => { if (source?.kind === "video" && playing) show(index + 1); });
player.addEventListener("error", () => { if (source && player.currentSrc === source.url) handleMediaError(); });

function revealControls() {
  clearTimeout(controlsTimer);
  controls.hidden = false;
  if (playing) controlsTimer = setTimeout(() => { controls.hidden = true; }, 4500);
}

function setPlaying(value) {
  playing = value;
  byId("toggle").textContent = playing ? "일시 정지" : "재생";
  if (playing) {
    blocked = false;
    message("");
  }
  requestPlayback();
  schedulePhoto();
  revealControls();
}

function setSound(value) {
  sound = value;
  blocked = false;
  byId("sound").textContent = sound ? "소리 끄기" : "소리 켜기";
  byId("sound").setAttribute("aria-pressed", String(sound));
  message("");
  requestPlayback();
}

function move(step) {
  failures = 0;
  if (!blocked) message("");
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
  setSound(Boolean(music));
  setPlaying(true);
  show(0);
});
stage.addEventListener("click", revealControls);
controls.addEventListener("focusin", () => clearTimeout(controlsTimer));
byId("toggle").addEventListener("click", () => setPlaying(blocked || !playing));
byId("previous").addEventListener("click", () => move(-1));
byId("next").addEventListener("click", () => move(1));
byId("sound").addEventListener("click", () => {
  setSound(!sound);
  revealControls();
});
byId("retry-play").addEventListener("click", () => setPlaying(true));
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
