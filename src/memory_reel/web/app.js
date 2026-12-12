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
  img.addEventListener("error", () => img.replaceWith(node("span", "no-preview", "미리보기 없음")), { once: true });
  return img;
};
const count = (n) => new Intl.NumberFormat("ko-KR").format(n);
const date = (value) => value ? value.replaceAll("-", ".") : "촬영일 미상";
const dateSource = {
  exif: "사진에 기록된 촬영일", "video-metadata": "동영상에 기록된 촬영일",
  path: "파일명 또는 폴더의 날짜", mtime: "파일 수정일", demo: "샘플 촬영일",
  takeout: "Google 포토에 기록된 촬영일",
};
const timelinePerson = () => (state.desk.timelinePeople || [])[$("timeline-person").value];

function ageMonths(day, birth) {
  const [year, month, dayOfMonth] = day.split("-").map(Number);
  const [birthYear, birthMonth, birthDay] = birth.split("-").map(Number);
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return (year - birthYear) * 12 + month - birthMonth
    - Number(dayOfMonth < Math.min(birthDay, daysInMonth));
}

function ageSection(day, source) {
  const birth = timelinePerson()?.birth;
  if (!birth || birth.length !== 10 || !day || day < birth || source === "mtime") return null;
  if (day === birth) return { key: "birth", title: "태어난 날" };
  const years = Math.floor(ageMonths(day, birth) / 12);
  return { key: String(years), title: `만 ${years}세` };
}
function ageAt(day, source) {
  const person = timelinePerson();
  if (!person || !day || source === "mtime") return "";
  const [year, month, dayOfMonth] = day.split("-").map(Number);
  const [birthYear, birthMonth] = person.birth.split("-").map(Number);
  if (year < birthYear) return "";
  if (!birthMonth) {
    const maximum = year - birthYear;
    if (!maximum) return "출생연도";
    return month === 12 && dayOfMonth === 31 ? `만 ${maximum}세` : `만 ${maximum - 1}~${maximum}세`;
  }
  if (day < person.birth) return "";
  const months = ageMonths(day, person.birth);
  const age = months >= 12 ? `만 ${Math.floor(months / 12)}세` : "생후";
  const remainder = months % 12;
  if (months >= 12) return age + (remainder ? ` ${remainder}개월` : "");
  if (remainder) return age + ` ${remainder}개월`;
  const days = Math.round((Date.parse(day) - Date.parse(person.birth)) / 86400000);
  return age + ` ${days}일`;
}
function ageLabel(item) {
  const age = ageAt(item.day, item.dateSource);
  return age && (item.dateSource === "path" ? age + " 추정" : age);
}
const visible = (id, show) => { $(id).hidden = !show; };
const demo = window.MemoryReelDemo;
const draftsKey = demo ? "memory-reel.public-demo.drafts.1" : "memory-reel.studio.drafts.1";
let drafts = {};
try { drafts = JSON.parse(localStorage.getItem(draftsKey)) || {}; } catch { /* an empty draft is usable */ }
const state = { desk: null, space: "demo", source: "", tag: "", overview: null, photos: [], total: 0,
  requests: 0, faces: null, references: [], detail: null, rendering: false, index: false };
const initialDraft = (title = "") => ({ title, width: "960", seconds: "2.5", photos: [] });
// The archive uses content IDs, so its draft is kept apart from one made with path IDs.
const draft = () => drafts[state.space === "library" && state.desk.archive ? "archive" : state.space] ??= initialDraft();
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
  // On a wide screen the draft is already in view, so show which panel it is.
  $("draft").animate([{ outline: "4px solid #7ba05b", outlineOffset: "2px" }, { outline: "4px solid #7ba05b00", outlineOffset: "2px" }],
    { duration: 1600, easing: "ease-in" });
  const chosen = draft().photos.length;
  notify(chosen ? `앨범 초안에 사진 ${count(chosen)}장이 담겨 있습니다.` : "앨범 초안이 비어 있습니다. 사진의 + 버튼을 눌러 담아 보세요.");
}

function renderSources() {
  const sources = $("sources");
  sources.replaceChildren();
  const all = state.desk.sources;
  if (!all.length) sources.append(node("p", "source-placeholder", "NAS · Drive · 로컬 폴더"));
  for (const source of all) {
    const name = source.name || source.path.split(/[\\/]/).filter(Boolean).at(-1) || source.path;
    const item = button("", "source-item" + (source.path === state.source ? " current" : ""),
      () => changeSpace("library", source.path));
    item.title = source.path;
    item.setAttribute("aria-pressed", String(source.path === state.source));
    item.append(node("b", null, name), node("span", null, count(source.count)));
    sources.append(item);
  }
  $("nav-count").textContent = all.length ? count(all.reduce((total, s) => total + s.count, 0)) : "";
  visible("refresh", all.length > 0 && !state.desk.archive);
  for (const el of document.querySelectorAll("[data-connect]")) el.hidden = Boolean(state.desk.archive);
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
  const library = state.space === "library" && !demo;
  const people = state.desk.timelinePeople || [];
  const selector = $("timeline-person");
  const previousPerson = selector.value;
  selector.replaceChildren(new Option("표시 안 함", ""), ...people.map((person, index) => new Option(person.name, index)));
  if (previousPerson !== "") selector.value = previousPerson;
  else if (people.length && !selector.dataset.initialized) {
    selector.value = "0";
    selector.dataset.initialized = "true";
  }
  visible("timeline-controls", library);
  visible("timeline-person-field", people.length > 0);
}

function changeSpace(space, source = "", tag = "", overview = null) {
  state.space = space;
  state.source = source;
  state.tag = tag;
  state.overview = overview;
  state.faces = null;
  state.references = [];
  $("search").value = "";
  $("year").value = "";
  $("media").value = "all";
  $("library-title").textContent = overview ? tag : space === "library" ? "촬영 타임라인" : "사진 보관함";
  visible("library-hero", !overview);
  visible("people", !overview);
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
  $("more").disabled = true;
  try {
    const params = new URLSearchParams({ space: state.space, source: state.source,
      q: $("search").value.trim(), tag: state.tag, year: $("year").value,
      sort: $("sort").value, offset: String(offset) });
    if (more && state.next) params.set("after", state.next);
    if (state.space === "library") params.set("media", $("media").value);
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
    state.next = data.next;
    renderPhotos(offset);
    return true;
  } catch (error) {
    if (state.requests === sequence) notify(error.message);
    return false;
  } finally {
    if (state.requests === sequence) $("more").disabled = false;
  }
}

function renderPhotos(start = 0) {
  const grid = $("photo-grid");
  const timeline = state.space === "library";
  const kind = $("media").value;
  const byAge = Boolean(timeline && state.overview && !state.faces && timelinePerson()?.birth.length === 10);
  if (byAge) start = 0;
  const sections = new Map();
  grid.classList.toggle("age-overview", byAge);
  const countLabel = state.faces ? "인물 후보 " : !timeline ? "샘플 사진 " :
    kind === "photo" ? "사진 " : kind === "video" ? "동영상 " : "사진·동영상 ";
  $("photo-count").textContent = countLabel + count(state.total) + (kind === "video" || timeline && kind === "all" && !state.faces ? "개" : "장");
  visible("face-context", state.references.length > 0);
  visible("run-face", !state.faces);
  $("face-label").textContent = state.faces ? "기준 얼굴과 비슷한 사진 후보" :
    "기준 얼굴 " + state.references.length + "/3장";
  visible("more", state.photos.length < state.total);
  $("more").textContent = "더 보기 · " + count(state.photos.length) + " / " + count(state.total);
  if (!start) grid.replaceChildren();
  if (!state.photos.length) {
    const empty = node("div", "empty");
    if (state.space === "library" && !state.desk.sources.length) {
      empty.append(node("p", null, "폴더를 연결하면 여기에 사진이 모입니다."),
        button("사진 폴더 연결", "button line", openConnection));
    } else {
      empty.textContent = "조건에 맞는 자료가 없습니다. 검색어나 필터를 바꿔보세요.";
    }
    grid.append(empty);
  }
  const active = new Set(draft().photos.map((photo) => photo.id));
  let previousSection = start ? state.photos[start - 1].day : undefined;
  for (const photo of state.photos.slice(start)) {
    const section = byAge ? ageSection(photo.day, photo.dateSource) : null;
    const sectionKey = section ? "age-" + section.key : photo.day;
    if (timeline && sectionKey !== previousSection) {
      const heading = node("h3", "timeline-day", section?.title || date(photo.day));
      if (section) {
        heading.id = "timeline-" + sectionKey;
        heading.tabIndex = -1;
        sections.set(section.key, { heading, title: section.title });
      }
      grid.append(heading);
      previousSection = sectionKey;
    }
    const isVideo = photo.kind === "video";
    const card = node("figure", "card");
    const media = node("div", "card-media");
    const show = button("", "card-open", () => isVideo ? showRecording(photo) : showPhoto(photo));
    show.setAttribute("aria-label", photo.title + " 자세히 보기");
    show.append(picture(photo.thumbnail));
    media.append(show);
    if (isVideo) {
      const badge = node("span", "video-badge", "▶ 동영상");
      badge.setAttribute("aria-hidden", "true");
      media.append(badge);
    } else {
      const add = button(active.has(photo.id) ? "✓" : "+", "card-select", () => togglePhoto(photo));
      add.dataset.photoId = photo.id;
      add.setAttribute("aria-label", photo.title + " 앨범 선택");
      add.setAttribute("aria-pressed", String(active.has(photo.id)));
      media.append(add);
    }
    const caption = node("figcaption");
    const time = node("time", "card-date", date(photo.day));
    time.dateTime = photo.day;
    caption.append(node("p", "card-title", photo.title));
    if (!timeline || byAge) caption.append(time);
    if (timeline) {
      const label = ageLabel(photo);
      if (label) {
        const age = node("p", "card-age", label);
        age.title = dateSource[photo.dateSource] || "";
        caption.append(age);
      } else if (photo.dateSource === "mtime") caption.append(node("p", "card-date", "촬영일 미상 · 파일 수정일"));
    }
    card.append(media, caption);
    grid.append(card);
  }
  const jumps = $("age-jumps");
  jumps.replaceChildren(...Array.from(sections.values(), ({ heading, title }) =>
    button(title, "chip", () => {
      heading.focus({ preventScroll: true });
      heading.scrollIntoView({ block: "start" });
    })));
  visible("age-jumps", sections.size > 1);
  const full = $("full-timeline");
  if (state.overview?.full && state.desk.tags.includes(state.overview.full)) {
    const hash = new URLSearchParams({ timeline: state.overview.full, person: timelinePerson()?.name || "" });
    full.href = "./#" + hash;
    visible("full-timeline", true);
  } else {
    visible("full-timeline", false);
  }
}

function showRecording(item) {
  const player = $("recording-player");
  $("recording-title").textContent = item.title;
  $("recording-date").textContent = [date(item.day), dateSource[item.dateSource], ageLabel(item)].filter(Boolean).join(" · ");
  $("recording-status").textContent = "";
  player.poster = item.thumbnail;
  player.src = item.stream;
  $("recording-dialog").showModal();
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

async function indexSources(paths, cached, faces, videos = false) {
  if (state.index) return;
  state.index = true;
  $("connect-submit").disabled = true;
  $("refresh").disabled = true;
  $("connect-status").textContent = videos ? "사진과 동영상을 읽고 있습니다…" : "사진을 읽고 있습니다…";
  if (!$("connection-dialog").open) notify("추가되거나 변경된 자료를 확인하고 있습니다.");
  try {
    const out = await read("/api/index", { paths, cached, faces, videos });
    state.desk = await read("/api/workspace");
    $("connection-dialog").close();
    changeSpace("library");
    const added = out.sources.reduce((sum, source) => sum + source.indexed, 0);
    const unreadable = out.sources.reduce((sum, source) => sum + source.unreadable, 0);
    const recordings = out.sources.reduce((sum, source) => sum + (source.videos?.indexed || 0), 0);
    const unreadableVideos = out.sources.reduce((sum, source) => sum + (source.videos?.unreadable || 0), 0);
    const result = ["사진 " + count(added) + "장 반영"];
    if (videos) result.push("동영상 " + count(recordings) + "개 반영");
    if (unreadable + unreadableVideos) result.push("읽지 못한 자료 " + count(unreadable + unreadableVideos) + "개");
    notify(out.faceError || result.join(" · "));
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
  $("photo-date").textContent = [date(photo.day), dateSource[photo.dateSource], ageLabel(photo), ...photo.tags].filter(Boolean).join(" · ");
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
$("media").addEventListener("change", () => {
  state.faces = null;
  state.references = [];
  state.tag = "";
  renderFilters();
  refreshPhotos();
});
$("timeline-person").addEventListener("change", () => renderPhotos());
$("full-timeline").addEventListener("click", (event) => {
  if (!state.overview?.full) return;
  event.preventDefault();
  history.pushState(null, "", event.currentTarget.href);
  changeSpace("library", "", state.overview.full);
});
window.addEventListener("popstate", () => {
  if (new URLSearchParams(location.hash.slice(1)).has("timeline")) location.reload();
});
$("more").addEventListener("click", () => refreshPhotos(true));
$("search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => refreshPhotos(), 160);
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
  indexSources([$("directory").value.trim()], $("syno-cache").checked, !$("face-option").hidden && $("face-index").checked, $("video-index").checked);
});
$("refresh").addEventListener("click", () => indexSources(state.desk.sources.map((x) => x.path), null, state.desk.faceSearch ? "existing" : false, true));
$("photo-pick").addEventListener("click", () => { if (state.detail) togglePhoto(state.detail); });
$("detect").addEventListener("click", faceBoxes);
$("render").addEventListener("click", makeVideo);
$("watch-sample").addEventListener("click", () => openSample());
$("play-video").addEventListener("click", () => playVideo($("video"), $("render-status")));
$("recording-dialog").addEventListener("close", () => {
  const player = $("recording-player");
  player.pause();
  player.removeAttribute("src");
  player.load();
});
$("recording-player").addEventListener("error", () => {
  $("recording-status").textContent = "이 브라우저에서 동영상을 재생할 수 없습니다.";
});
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
    const opening = new URLSearchParams(location.hash.slice(1));
    const timeline = opening.get("timeline");
    if (!demo && timeline && state.desk.tags.includes(timeline)) {
      $("sort").value = "oldest";
      const overview = opening.get("view") === "age" ? { full: opening.get("full") } : null;
      changeSpace("library", "", timeline, overview);
      const person = (state.desk.timelinePeople || []).findIndex((item) => item.name === opening.get("person"));
      if (person >= 0) $("timeline-person").value = String(person);
      return;
    }
    changeSpace("demo");
  } catch (error) { $("photo-count").textContent = error.message; }
}
start();
