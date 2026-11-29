const $ = (id) => document.getElementById(id);
const node = (tag, className, text) => {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text != null) el.textContent = text;
  return el;
};
const button = (label, className, action) => {
  const el = node("button", className, label);
  el.type = "button";
  el.addEventListener("click", action);
  return el;
};
const picture = (url, alt = "") => {
  const img = node("img");
  img.alt = alt;
  img.src = url;
  img.loading = "lazy";
  return img;
};
const count = (n) => new Intl.NumberFormat("ko-KR").format(n);
const date = (value) => value ? value.replaceAll("-", ".") : "촬영일 미상";
const visible = (id, show) => { $(id).hidden = !show; };
const demo = window.MemoryReelDemo;
const draftsKey = demo ? "memory-reel.public-demo.drafts.1" : "memory-reel.studio.drafts.1";
let drafts = {};
try { drafts = JSON.parse(localStorage.getItem(draftsKey)) || {}; } catch { /* an empty draft is usable */ }
const state = { desk: null, space: "demo", source: "", tag: "", photos: [], total: 0,
  requests: 0, faces: null, references: [], detail: null, rendering: false, index: false };
const initialDraft = (title = "") => ({ title, width: "960", seconds: "2.5", photos: [] });
const draft = () => drafts[state.space] ??= initialDraft();
const save = () => {
  try { localStorage.setItem(draftsKey, JSON.stringify(drafts)); } catch { /* use the active tab */ }
};
const thumbFor = (id) => demo ? demo.thumbnail(id) : "/api/photo/" + id;
let toastTimer, searchTimer;

async function read(path, data) {
  if (demo) return demo.read(path, data);
  const options = data === undefined ? {} : { method: "POST", headers: {
    "Content-Type": "application/json", "X-Memory-Reel": state.desk.token,
  }, body: JSON.stringify(data) };
  const res = await fetch(path, options);
  const out = await res.json();
  if (!res.ok) throw new Error(out.error || "요청을 마치지 못했습니다.");
  return out;
}

function notify(message) {
  $("toast").textContent = message;
  visible("toast", true);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => visible("toast", false), 3600);
}

function showDraft() {
  $("draft-heading").focus({ preventScroll: true });
  $("draft").scrollIntoView({ block: "nearest" });
}

function renderSources() {
  const sources = $("sources");
  sources.replaceChildren();
  const all = state.desk.sources;
  if (!all.length) sources.append(node("p", "source-placeholder", "NAS · Drive · 로컬 폴더"));
  for (const source of all) {
    const name = source.path.split(/[\\/]/).filter(Boolean).at(-1) || source.path;
    const item = button("", "source-item" + (source.path === state.source ? " current" : ""),
      () => changeSpace("library", source.path));
    item.title = source.path;
    item.setAttribute("aria-pressed", String(source.path === state.source));
    item.append(node("b", null, name), node("span", null, count(source.count)));
    sources.append(item);
  }
  $("nav-count").textContent = all.length ? count(all.reduce((total, s) => total + s.count, 0)) : "";
  visible("refresh", all.length > 0);
}

function renderFilters() {
  const tags = state.space === "demo" ? state.desk.demoTags : state.desk.tags;
  const container = $("people");
  container.replaceChildren();
  for (const option of ["", ...tags]) {
    const chip = button(option || "전체", "chip", () => {
      state.tag = option;
      state.faces = null;
      renderFilters();
      refreshPhotos();
    });
    chip.setAttribute("aria-pressed", String(option === state.tag && !state.faces));
    container.append(chip);
  }
  const year = $("year");
  const current = year.value;
  const years = state.space === "demo" ? state.desk.demoYears : state.desk.years;
  year.replaceChildren(new Option("모든 연도", ""), ...years.map((y) => new Option(y + "년", y)));
  if (years.includes(current)) year.value = current;
}

function changeSpace(space, source = "") {
  state.space = space;
  state.source = source;
  state.tag = "";
  state.faces = null;
  state.references = [];
  $("search").value = "";
  $("year").value = "";
  $("location").textContent = demo ? "공개 체험" : source ? source.split(/[\\/]/).filter(Boolean).at(-1) : space === "demo" ? "샘플 보관함" : "내 보관함";
  for (const id of ["demo", "library"]) {
    $("nav-" + id).classList.toggle("active", id === space);
    $("nav-" + id).setAttribute("aria-pressed", String(id === space));
  }
  $("album-title").value = draft().title;
  $("resolution").value = demo ? "960" : draft().width;
  $("seconds").value = draft().seconds;
  $("audio-path").value = "";
  visible("audio-field", false);
  showVideo(draft().output);
  if (!state.rendering && !draft().output) $("render-status").textContent = "";
  renderFilters();
  renderSources();
  renderDraft();
  refreshPhotos();
}

async function refreshPhotos(more = false) {
  const sequence = ++state.requests;
  const offset = more ? state.photos.length : 0;
  try {
    const params = new URLSearchParams({ space: state.space, source: state.source,
      q: $("search").value.trim(), tag: state.tag, year: $("year").value,
      sort: $("sort").value, offset: String(offset) });
    let data;
    if (state.faces) {
      let photos = state.faces.items.filter((p) => (!params.get("year") || p.day.startsWith(params.get("year")))
        && (!params.get("q") || p.title.toLocaleLowerCase().includes(params.get("q").toLocaleLowerCase())));
      if (params.get("sort") === "oldest") photos = photos.slice().sort((a, b) => a.day.localeCompare(b.day));
      data = { total: photos.length, items: photos.slice(offset, offset + 24) };
    } else {
      data = await read("/api/photos?" + params);
    }
    if (state.requests !== sequence) return false;
    state.photos = more ? [...state.photos, ...data.items] : data.items;
    state.total = data.total;
    renderPhotos();
    return true;
  } catch (error) {
    if (state.requests === sequence) notify(error.message);
    return false;
  }
}

function renderPhotos() {
  const grid = $("photo-grid");
  $("photo-count").textContent = (state.faces ? "인물 후보 " : state.space === "demo" ? "샘플 사진 " : "사진 ") + count(state.total) + "장";
  visible("face-context", state.references.length > 0);
  visible("run-face", !state.faces);
  $("face-label").textContent = state.faces ? "기준 얼굴과 비슷한 사진 후보" :
    "기준 얼굴 " + state.references.length + "/3장";
  visible("more", state.photos.length < state.total);
  grid.replaceChildren();
  if (!state.photos.length) {
    const empty = node("div", "empty");
    if (state.space === "library" && !state.desk.sources.length) {
      empty.append(node("p", null, "폴더를 연결하면 여기에 사진이 모입니다."),
        button("사진 폴더 연결", "button line", openConnection));
    } else {
      empty.textContent = "조건에 맞는 사진이 없습니다. 검색어나 필터를 바꿔보세요.";
    }
    grid.append(empty);
  }
  const active = new Set(draft().photos.map((photo) => photo.id));
  for (const photo of state.photos) {
    const card = node("figure", "card");
    const media = node("div", "card-media");
    const show = button("", "card-open", () => showPhoto(photo));
    show.setAttribute("aria-label", photo.title + " 자세히 보기");
    show.append(picture(photo.thumbnail));
    const add = button(active.has(photo.id) ? "✓" : "+", "card-select", () => togglePhoto(photo));
    add.dataset.photoId = photo.id;
    add.setAttribute("aria-label", photo.title + " 앨범 선택");
    add.setAttribute("aria-pressed", String(active.has(photo.id)));
    media.append(show, add);
    const caption = node("figcaption");
    const time = node("time", "card-date", date(photo.day));
    time.dateTime = photo.day;
    caption.append(node("p", "card-title", photo.title), time);
    card.append(media, caption);
    grid.append(card);
  }
}

function renderSelection() {
  const active = new Set(draft().photos.map((p) => p.id));
  for (const el of $("photo-grid").querySelectorAll("[data-photo-id]")) {
    const added = active.has(el.dataset.photoId);
    el.textContent = added ? "✓" : "+";
    el.setAttribute("aria-pressed", String(added));
  }
  if (state.detail && $("photo-dialog").open) {
    $("photo-pick").textContent = active.has(state.detail.id) ? "앨범에서 빼기" : "앨범에 추가";
  }
}

function togglePhoto(photo) {
  const current = draft();
  const index = current.photos.findIndex((item) => item.id === photo.id);
  if (index >= 0) current.photos.splice(index, 1);
  else if (current.photos.length < 200) current.photos.push({ id: photo.id, title: photo.title, day: photo.day });
  else return notify("앨범에 사진을 최대 200장까지 넣을 수 있습니다.");
  save();
  renderSelection();
  renderDraft();
}

function renderDraft() {
  const current = draft();
  const ordered = [...current.photos].sort((a, b) => a.day.localeCompare(b.day) || a.id.localeCompare(b.id));
  const first = ordered[0];
  const duration = ordered.length * Number(current.seconds) + Math.max(Number(current.seconds), 62 / 24);
  const rounded = Math.round(duration);
  const estimate = rounded >= 60 ? Math.floor(rounded / 60) + "분 " + (rounded % 60) + "초" : rounded + "초";
  $("draft-meta").textContent = ordered.length ? count(ordered.length) + "장 · 약 " + estimate : "선택한 사진 0장";
  if (first) $("poster").src = thumbFor(first.id);
  else $("poster").removeAttribute("src");
  $("poster-label").textContent = first ? current.title.trim() || "우리의 앨범" : "사진을 골라보세요";
  visible("poster", Boolean(first));
  visible("clear-selection", Boolean(first));
  visible("tag-button", Boolean(first) && state.space === "library");
  $("render").disabled = !first || state.rendering;
  const container = $("film");
  container.replaceChildren();
  if (!first) container.append(node("p", "quiet", "사진의 + 버튼으로 초안에 추가하세요."));
  for (const p of ordered) {
    const frame = node("div", "frame");
    const erase = button("×", "", () => togglePhoto(p));
    erase.setAttribute("aria-label", p.title + " 빼기");
    const time = node("time", null, date(p.day));
    time.dateTime = p.day;
    frame.append(picture(thumbFor(p.id), p.title), erase, time);
    container.append(frame);
  }
}
function resetSettings() {
  Object.assign(draft(), { title: $("album-title").value, width: $("resolution").value, seconds: $("seconds").value });
  save();
  renderDraft();
}

function openConnection() {
  if (!state.desk) return;
  $("connect-status").textContent = "";
  visible("face-option", Boolean(state.desk.faceEngine));
  $("face-option-label").textContent = "인물 검색 인덱스도 만들기 (" + state.desk.faceEngine + ")";
  $("connection-dialog").showModal();
}

async function indexSources(paths, cached, faces) {
  if (state.index) return;
  state.index = true;
  $("connect-submit").disabled = true;
  $("refresh").disabled = true;
  $("connect-status").textContent = "폴더의 사진을 읽고 있습니다…";
  if (!$("connection-dialog").open) notify("폴더에서 새로 추가되거나 바뀐 사진을 확인하고 있습니다.");
  try {
    const out = await read("/api/index", { paths, cached, faces });
    state.desk = await read("/api/workspace");
    $("connection-dialog").close();
    changeSpace("library");
    const added = out.sources.reduce((sum, source) => sum + source.indexed, 0);
    const unreadable = out.sources.reduce((sum, source) => sum + source.unreadable, 0);
    notify(out.faceError || ("추가·변경 " + count(added) + "장 처리" + (unreadable ? " · 읽지 못한 사진 " + count(unreadable) + "장" : "")));
  } catch (error) {
    if ($("connection-dialog").open) $("connect-status").textContent = error.message;
    else notify(error.message);
  } finally {
    state.index = false;
    $("connect-submit").disabled = false;
    $("refresh").disabled = false;
  }
}

function showPhoto(photo) {
  state.detail = photo;
  $("photo-title").textContent = photo.title;
  $("photo-date").textContent = [date(photo.day), ...photo.tags].join(" · ");
  $("large-photo").src = photo.thumbnail + "?full=1";
  $("large-photo").alt = photo.title;
  $("face-boxes").replaceChildren();
  $("photo-status").textContent = "";
  visible("detect", state.space === "library" && state.desk.faceSearch);
  $("photo-dialog").showModal();
  renderSelection();
}

async function faceBoxes() {
  const photo = state.detail;
  if (!photo) return;
  $("detect").disabled = true;
  $("photo-status").textContent = "기준 사진의 얼굴을 찾는 중…";
  try {
    const result = await read("/api/faces/" + photo.id);
    if (state.detail !== photo || !$("photo-dialog").open) return;
    const boxes = $("face-boxes");
    boxes.replaceChildren();
    for (const face of result.faces) {
      const [x, y, w, h] = face.box;
      const action = button("", "face-box", () => addReference(photo, face.number));
      action.setAttribute("aria-label", face.number + "번 얼굴을 기준으로 추가");
      Object.assign(action.style, { left: x * 100 + "%", top: y * 100 + "%", width: w * 100 + "%", height: h * 100 + "%" });
      action.append(node("span", null, face.number));
      boxes.append(action);
    }
    $("photo-status").textContent = "같은 사람의 얼굴을 기준으로 고르세요. 다른 사진에서도 추가할 수 있습니다.";
  } catch (error) {
    if (state.detail === photo) $("photo-status").textContent = error.message;
  } finally { $("detect").disabled = false; }
}

function addReference(photo, face) {
  const present = state.references.find((r) => r.id === photo.id);
  if (present) present.face = face;
  else if (state.references.length < 3) state.references.push({ id: photo.id, face });
  else return notify("기준 얼굴을 세 장까지 사용할 수 있습니다.");
  state.faces = null;
  $("photo-dialog").close();
  notify("기준 얼굴을 골랐습니다. 같은 사람의 사진을 더 골라도 됩니다.");
  renderFilters();
  refreshPhotos();
}

async function searchFaces() {
  const control = $("run-face");
  const space = state.space;
  control.disabled = true;
  control.textContent = "검색 중…";
  try {
    const results = await read("/api/person-search", { references: state.references });
    if (state.space !== space || !state.references.length) return;
    state.faces = results;
    state.tag = "";
    $("search").value = "";
    $("year").value = "";
    $("sort").value = "newest";
    renderFilters();
    await refreshPhotos();
    $("library").scrollIntoView({ block: "start" });
  } catch (error) { notify(error.message); }
  finally { control.disabled = false; control.textContent = "후보 찾기"; }
}

function playVideo(player, status) {
  player.play().catch((error) => {
    if (error.name !== "AbortError") status.textContent = "영상을 재생할 수 없습니다. MP4를 내려받아 열어 보세요.";
  });
}

function openSample(autoplay = true) {
  const player = $("sample-video");
  const dialog = $("sample-dialog");
  if (!player.hasAttribute("src")) player.src = player.dataset.src;
  $("sample-status").textContent = "";
  dialog.showModal();
  if (autoplay) playVideo(player, $("sample-status"));
}

function showVideo(output) {
  if (!output || !(demo ? output.url.startsWith("blob:") : /^\/api\/video\/[a-f0-9]{24}$/.test(output.url))) {
    visible("render-result", false);
    $("video").removeAttribute("src");
    return;
  }
  const player = $("video");
  if (player.getAttribute("src") !== output.url) player.src = output.url;
  if (output.poster) player.poster = output.poster;
  else player.removeAttribute("poster");
  const download = $("download");
  download.href = demo ? output.url : output.url + "?download=1";
  if (demo) {
    download.download = "memory-reel-demo." + output.extension;
    download.textContent = output.extension.toUpperCase() + " 내려받기";
  }
  $("render-status").textContent = "완성 · " + count(output.photos) + "장 · " + Math.round(output.duration) + "초";
  visible("render-result", true);
}

async function makeVideo() {
  const current = draft();
  const poster = $("poster").getAttribute("src");
  state.rendering = true;
  visible("render-result", false);
  $("render-status").textContent = demo ? "이 브라우저에서 샘플 영상을 만드는 중…" : "선택한 원본 사진으로 영상을 만드는 중…";
  renderDraft();
  try {
    const {id} = await read("/api/render", {
      ids: current.photos.map((p) => p.id),
      settings: { title: current.title, width: demo ? 960 : Number(current.width), seconds: Number(current.seconds),
        audio: $("audio-field").hidden ? "" : $("audio-path").value.trim() },
    });
    for (;;) {
      const job = await read("/api/job/" + id);
      if (job.state === "error") throw new Error(job.error);
      if (job.state === "done") {
        const output = { url: job.url, photos: job.photos, duration: job.duration, extension: job.extension, poster };
        if (!demo) {
          current.output = output;
          save();
        }
        if (current === draft()) {
          showVideo(output);
          $("render-result").scrollIntoView({ block: "nearest" });
        } else notify("앨범 영상이 완성됐습니다.");
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 850));
    }
  } catch (error) { $("render-status").textContent = error.message; }
  finally { state.rendering = false; renderDraft(); }
}

for (const el of document.querySelectorAll("[data-connect]")) el.addEventListener("click", openConnection);
for (const el of document.querySelectorAll("[data-close]")) el.addEventListener("click", () => el.closest("dialog").close());
$("nav-demo").addEventListener("click", () => changeSpace("demo"));
$("nav-library").addEventListener("click", () => changeSpace("library"));
$("nav-reel").addEventListener("click", showDraft);
$("show-draft").addEventListener("click", showDraft);
$("sort").addEventListener("change", () => refreshPhotos());
$("year").addEventListener("change", () => refreshPhotos());
$("more").addEventListener("click", () => refreshPhotos(true));
$("search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(refreshPhotos, 160);
});
$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  clearTimeout(searchTimer);
  refreshPhotos();
});
$("run-face").addEventListener("click", searchFaces);
$("clear-face").addEventListener("click", () => { state.faces = null; state.references = []; renderFilters(); refreshPhotos(); });
$("clear-selection").addEventListener("click", () => { draft().photos = []; save(); renderSelection(); renderDraft(); });
$("album-title").addEventListener("input", () => {
  draft().title = $("album-title").value;
  if (draft().photos.length) $("poster-label").textContent = draft().title.trim() || "우리의 앨범";
  save();
});
$("resolution").addEventListener("change", resetSettings);
$("seconds").addEventListener("change", resetSettings);
$("audio-toggle").addEventListener("click", () => {
  visible("audio-field", $("audio-field").hidden);
  if (!$("audio-field").hidden) $("audio-path").focus();
});
$("connection-form").addEventListener("submit", (event) => {
  event.preventDefault();
  indexSources([$("directory").value.trim()], $("syno-cache").checked, !$("face-option").hidden && $("face-index").checked);
});
$("refresh").addEventListener("click", () => indexSources(state.desk.sources.map((x) => x.path), null, state.desk.faceSearch ? "existing" : false));
$("photo-pick").addEventListener("click", () => { if (state.detail) togglePhoto(state.detail); });
$("detect").addEventListener("click", faceBoxes);
$("render").addEventListener("click", makeVideo);
$("watch-sample").addEventListener("click", () => openSample());
$("play-video").addEventListener("click", () => playVideo($("video"), $("render-status")));
$("sample-dialog").addEventListener("close", () => $("sample-video").pause());
for (const [player, status] of [["sample-video", "sample-status"], ["video", "render-status"]]) {
  $(player).addEventListener("error", () => {
    if ($(player).hasAttribute("src")) $(status).textContent = "영상을 불러오지 못했습니다. MP4를 내려받아 열어 보세요.";
  });
}
$("tag-button").addEventListener("click", () => { $("tag-status").textContent = ""; $("tag-dialog").showModal(); });
$("tag-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const control = event.submitter;
  control.disabled = true;
  try {
    const result = await read("/api/tag", { label: $("new-tag").value, ids: draft().photos.map((p) => p.id) });
    state.desk = await read("/api/workspace");
    $("tag-dialog").close();
    $("new-tag").value = "";
    renderFilters();
    refreshPhotos();
    notify(result.photos + "장에 ‘" + result.tag + "’ 태그를 붙였습니다.");
  } catch (error) { $("tag-status").textContent = error.message; }
  finally { control.disabled = false; }
});

async function start() {
  try {
    state.desk = await read("/api/workspace");
    if (state.desk.demoCount) {
      const sample = await read("/api/photos?space=demo");
      $("hero-photo").src = sample.items[0].thumbnail + "?full=1";
      visible("hero-photo", true);
      visible("watch-sample", true);
      $("sample-video").poster = sample.items[7].thumbnail + "?full=1";
      if (location.hash === "#sample") openSample(false);
      if (!drafts.demo) {
        drafts.demo = initialDraft("우리 가족의 사계절");
        drafts.demo.photos = [sample.items[7], sample.items[5], sample.items[0]]
          .filter(Boolean).map((p) => ({ id: p.id, title: p.title, day: p.day }));
      }
    }
    changeSpace("demo");
  } catch (error) { $("photo-count").textContent = error.message; }
}
start();
