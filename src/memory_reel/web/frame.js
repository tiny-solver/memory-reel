const byId = (id) => document.getElementById(id);
const stage = byId("stage");
const controls = byId("controls");
const player = byId("player");
const picture = byId("picture");
const progress = byId("scene-progress");
const noteDialog = byId("note-dialog");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
let items = [];
let seconds;
let music;
let musicPosition = 0;
let source;
let index = 0;
let slideshowTimer;
let photoDeadline;
let photoRemaining = 0;
let animationFrame;
let noteWasPlaying;
let audioContext;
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
    const playlist = await response.json();
    ({items, seconds, music} = playlist);
    byId("record").hidden = !playlist.notes;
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

function stopPhotoClock() {
  clearTimeout(slideshowTimer);
  if (photoDeadline === undefined) return;
  photoRemaining = Math.max(0, photoDeadline - performance.now());
  photoDeadline = undefined;
}

function schedulePhoto() {
  const image = picture.firstElementChild;
  if (photoDeadline !== undefined || !playing || picture.hidden || !image?.complete || !image.naturalWidth) return;
  photoDeadline = performance.now() + photoRemaining;
  slideshowTimer = setTimeout(() => show(index + 1), photoRemaining);
}

function paintProgress(now = performance.now()) {
  let duration;
  let elapsed = 0;
  if (picture.hidden) {
    duration = player.duration;
    if (source?.kind === "video" && player.currentSrc === source.url) elapsed = player.currentTime;
  } else {
    duration = seconds;
    const remaining = photoDeadline === undefined ? photoRemaining : photoDeadline - now;
    elapsed = duration - remaining / 1000;
  }
  if (reducedMotion.matches) elapsed = Math.floor(elapsed);
  const value = duration > 0 && Number.isFinite(duration) ? Math.max(0, Math.min(1, elapsed / duration)) : 0;
  if (Math.abs(progress.value - value) >= .001) progress.value = value;
}

function animateProgress(now) {
  paintProgress(now);
  animationFrame = playing ? requestAnimationFrame(animateProgress) : undefined;
}

function enableSlideSound() {
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (!Audio) return;
  try {
    audioContext ||= new Audio();
    audioContext.resume().catch(() => {});
  } catch { /* Playback still works if audio synthesis is unavailable. */ }
}

function playSlideSound() {
  if (!sound || audioContext?.state !== "running") return;
  const start = audioContext.currentTime;
  const tone = audioContext.createOscillator();
  const level = audioContext.createGain();
  tone.frequency.setValueAtTime(640, start);
  tone.frequency.exponentialRampToValueAtTime(470, start + .12);
  level.gain.setValueAtTime(.001, start);
  level.gain.linearRampToValueAtTime(.032, start + .014);
  level.gain.exponentialRampToValueAtTime(.001, start + .16);
  tone.connect(level);
  level.connect(audioContext.destination);
  tone.start(start);
  tone.stop(start + .17);
}

function updateCaption() {
  const {place, story} = items[index]?.note || {};
  const fields = [["caption-place", place], ["caption-story", story]];
  for (const [id, text] of fields) {
    byId(id).textContent = text || "";
    byId(id).hidden = !text;
  }
  byId("scene-caption").hidden = !place && !story;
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
  const previous = picture.firstElementChild || (source?.kind === "video" && player);
  stopPhotoClock();
  photoRemaining = seconds * 1000;
  progress.value = 0;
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
      if (previous && playing) {
        image.classList.add("arriving");
        playSlideSound();
      }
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
  updateCaption();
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
    if (animationFrame === undefined) animationFrame = requestAnimationFrame(animateProgress);
    schedulePhoto();
  } else {
    stopPhotoClock();
    cancelAnimationFrame(animationFrame);
    animationFrame = undefined;
    paintProgress();
  }
  requestPlayback();
  revealControls();
}

function setSound(value) {
  sound = value;
  if (sound) enableSlideSound();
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

function startNote() {
  const note = items[index].note || {};
  noteWasPlaying = playing;
  setPlaying(false);
  byId("note-place").value = note.place || "";
  byId("note-story").value = note.story || "";
  byId("note-status").textContent = "";
  noteDialog.showModal();
}

byId("record").addEventListener("click", startNote);
byId("note-cancel").addEventListener("click", () => noteDialog.close());
noteDialog.addEventListener("close", () => setPlaying(noteWasPlaying));
noteDialog.addEventListener("cancel", (event) => {
  if (byId("note-save").disabled) event.preventDefault();
});
byId("note-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const item = items[index];
  const note = {
    place: byId("note-place").value,
    story: byId("note-story").value,
    version: item.note?.version || 0,
  };
  byId("note-save").disabled = byId("note-cancel").disabled = true;
  try {
    const response = await fetch(`./notes/${index}`, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(note),
    });
    if (response.status === 409) {
      byId("note-status").textContent = "다른 기기에서 먼저 기록했어요. 입력한 내용은 남아 있으니 필요하면 복사한 뒤 화면을 새로고침하세요.";
      return;
    }
    if (!response.ok) throw new Error();
    item.note = await response.json();
    updateCaption();
    noteDialog.close();
  } catch {
    byId("note-status").textContent = "기록을 저장하지 못했어요. 연결을 확인하고 다시 눌러 주세요.";
  } finally {
    byId("note-save").disabled = byId("note-cancel").disabled = false;
  }
});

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
  if (stage.hidden || noteDialog.open) return;
  if (event.key === "ArrowLeft") move(-1);
  if (event.key === "ArrowRight") move(1);
});

const code = location.hash.slice(1);
if (code) history.replaceState(null, "", location.pathname);
connect(code);
