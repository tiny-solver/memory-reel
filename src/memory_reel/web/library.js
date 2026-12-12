"use strict";
// 내 사진 보관함: 타임라인 · 인물 · 장소 · 앨범. 주소는 #/… 로만 바뀐다.

const $ = (selector) => document.querySelector(selector);
const state = { token: "", people: null, view: "", query: {}, items: [], next: null, loading: false, birth: null, index: 0 };
const WEEK = ["일", "월", "화", "수", "목", "금", "토"];

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

async function api(path, body) {
  const options = body ? { method: "POST", headers: { "Content-Type": "application/json", "X-Memory-Reel": state.token }, body: JSON.stringify(body) } : {};
  const response = await fetch("/api/library/" + path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "요청을 처리하지 못했습니다.");
  return data;
}

const enc = (text) => encodeURIComponent(text);
const thumb = (id) => `/api/library/thumb/${id}`;
const face = (name) => `/api/library/face/${name}`;
const fmtDay = (day) => { const d = new Date(day + "T12:00:00"); return `${d.getFullYear()}년 ${d.getMonth() + 1}월 ${d.getDate()}일 (${WEEK[d.getDay()]})`; };
const period = (first, last) => first && last ? (first.slice(0, 4) === last.slice(0, 4) ? first.slice(0, 7).replace("-", ".") + (first.slice(0, 7) !== last.slice(0, 7) ? "–" + last.slice(5, 7) : "") : `${first.slice(0, 4)}–${last.slice(0, 4)}`) : "";

function age(birth, day) {
  if (!birth) return "";
  const b = birth.length === 4 ? birth + "-07-01" : birth;
  const [by, bm, bd] = b.split("-").map(Number);
  const [y, m, d] = day.split("-").map(Number);
  let years = y - by - ((m < bm || (m === bm && d < bd)) ? 1 : 0);
  if (years < 0) return "";
  if (years === 0) {
    const months = (y - by) * 12 + (m - bm) - (d < bd ? 1 : 0);
    return `생후 ${Math.max(0, months)}개월`;
  }
  return `만 ${years}살`;
}

function setHeader(title, subtitle = "", actions = []) {
  $("#title").textContent = title;
  $("#subtitle").textContent = subtitle;
  $("#actions").replaceChildren(...actions);
  document.title = `${title} · 내 사진 보관함`;
}

function setNav(view) {
  for (const link of document.querySelectorAll(".side nav a")) {
    link.toggleAttribute("aria-current", link.dataset.view === view);
    if (link.dataset.view === view) link.setAttribute("aria-current", "page");
  }
}

async function loadPeople(force = false) {
  if (!state.people || force) state.people = await api("people");
  return state.people;
}
const personById = (id) => (state.people?.people || []).find((p) => p.id === Number(id));
const groupById = (id) => (state.people?.groups || []).find((g) => g.id === Number(id));

// Timeline ---------------------------------------------------------------
async function showTimeline(query, title, subtitle, actions = []) {
  state.view = "timeline";
  state.query = query;
  state.items = [];
  state.next = null;
  setHeader(title, subtitle, actions);
  $("#content").replaceChildren(el("p", { class: "empty", text: "불러오는 중…" }));
  await loadPage(true);
}

function params(extra = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries({ ...state.query, ...extra })) if (value !== undefined && value !== "") search.set(key, value);
  return search.toString();
}

async function loadPage(reset, before) {
  if (state.loading) return;
  state.loading = true;
  try {
    const data = await api("timeline?" + params(before ? { before } : state.next && !reset ? { before: state.next } : {}));
    if (reset) {
      $("#content").replaceChildren();
      state.items = [];
      renderMonths(data.months);
      if (!data.items.length) $("#content").append(el("p", { class: "empty", text: "이 보기에 맞는 사진이 없습니다." }));
      const sub = $("#subtitle");
      sub.textContent = [sub.dataset.base, `${data.total.toLocaleString()}개`].filter(Boolean).join(" · ");
    }
    appendItems(data.items);
    state.next = data.next;
    $("#sentinel")?.remove();
    if (state.next) {
      const sentinel = el("button", { id: "sentinel", class: "btn more", type: "button", text: "더 보기", onclick: () => loadPage(false) });
      $("#content").append(sentinel);
      observer.observe(sentinel);
    }
  } catch (error) {
    $("#content").replaceChildren(el("p", { class: "empty", text: error.message }));
  } finally {
    state.loading = false;
  }
}

const observer = new IntersectionObserver((entries) => {
  if (entries.some((e) => e.isIntersecting) && state.next) loadPage(false);
}, { rootMargin: "800px" });

function appendItems(items) {
  const content = $("#content");
  let lastDay = state.items.length ? state.items[state.items.length - 1].day : null;
  let grid = content.querySelector(".grid:last-of-type");
  for (const item of items) {
    const index = state.items.length;
    state.items.push(item);
    if (item.day !== lastDay) {
      lastDay = item.day;
      const places = [...new Set(items.filter((x) => x.day === item.day && x.place).map((x) => x.place))].slice(0, 3);
      const month = item.day.slice(0, 7);
      const mark = content.querySelector(`[data-month="${month}"]`) ? null : month;
      content.append(el("div", { class: "day month-mark", "data-month": mark },
        el("h2", { text: fmtDay(item.day) }),
        state.birth ? el("span", { text: age(state.birth, item.day) }) : null,
        places.length ? el("span", { text: places.join(" / ") }) : null));
      grid = el("div", { class: "grid" });
      content.append(grid);
    }
    grid.append(el("div", { class: "cell" }, el("button", { class: "tile", type: "button", title: item.name, onclick: () => openViewer(index) },
      el("img", { src: thumb(item.id), loading: "lazy", alt: "" }),
      item.kind === "video" ? el("span", { class: "badge", text: item.duration ? `▶ ${Math.round(item.duration)}초` : "▶" }) : null), markButton(item.id, item.name)));
  }
  const sentinel = $("#sentinel");
  if (sentinel) content.append(sentinel);
}

function renderMonths(months) {
  const rail = $("#months");
  rail.replaceChildren();
  let year = "";
  for (const { month, count } of months) {
    if (month.slice(0, 4) !== year) {
      year = month.slice(0, 4);
      rail.append(el("a", { class: "year", href: "#", text: year, onclick: (e) => { e.preventDefault(); jump(month); } }));
    }
    rail.append(el("a", { href: "#", title: `${count}개`, text: `${Number(month.slice(5))}월`, onclick: (e) => { e.preventDefault(); jump(month); } }));
  }
  rail.hidden = !months.length;
}

async function jump(month) {
  const existing = document.querySelector(`[data-month="${month}"]`);
  if (existing) { existing.scrollIntoView({ behavior: "smooth" }); return; }
  const { before } = await api("month?" + params({ month }));
  $("#content").replaceChildren();
  state.items = [];
  state.next = null;
  state.loading = false;
  const data = await api("timeline?" + params({ before }));
  appendItems(data.items);
  state.next = data.next;
  if (state.next) {
    const sentinel = el("button", { id: "sentinel", class: "btn more", type: "button", text: "더 보기", onclick: () => loadPage(false) });
    $("#content").append(sentinel);
    observer.observe(sentinel);
  }
  window.scrollTo(0, 0);
}

// Viewer -----------------------------------------------------------------
async function openViewer(index) {
  state.index = index;
  const item = state.items[index];
  if (!item) return;
  const dialog = $("#viewer");
  if (!dialog.open) dialog.showModal();
  const stage = $("#stage");
  stage.replaceChildren(item.kind === "video"
    ? el("video", { src: `/api/library/video/${item.id}`, controls: true, autoplay: true, poster: thumb(item.id), playsinline: true })
    : el("img", { src: `/api/library/preview/${item.id}`, alt: item.name }));
  const info = $("#info");
  info.replaceChildren(el("h2", { text: fmtDay(item.day) }), el("p", { class: "path", text: "불러오는 중…" }));
  try {
    const asset = await api("asset/" + item.id);
    if (state.index !== index) return;
    const people = asset.faces.filter((f) => f.person_id && f.name);
    const unique = [...new Map(people.map((f) => [f.person_id, f])).values()];
    const sources = { exif: "사진 정보", video: "동영상 정보", takeout: "Google 기록", filename: "파일 이름", folder: "폴더(월까지만)", mtime: "파일 시각" };
    const gps = { exif: "사진 위치", video: "동영상 위치", takeout: "Google 기록", nearby: "같은 날 가까운 사진" };
    const place = asset.place ? [asset.place.local, asset.place.city, asset.place.region, asset.place.country].filter(Boolean) : [];
    info.replaceChildren(
      el("h2", { text: fmtDay(item.day) }),
      el("p", { class: "path", text: `${asset.taken.slice(11, 16)} · 날짜 근거: ${sources[asset.date_source] || asset.date_source}` }),
      el("dl", {},
        el("dt", { text: "사람" }),
        el("dd", {}, unique.length ? unique.map((f) => el("a", { class: "chip person" + (f.confirmed ? "" : " guess"), href: `#/person/${f.person_id}`, onclick: closeViewer, text: f.name + (f.confirmed ? "" : " ?") })) : "얼굴 없음"),
        el("dt", { text: "장소" }),
        el("dd", {}, place.length ? [
          el("a", { class: "chip", href: placeHash(asset.place, "local"), onclick: closeViewer, text: place.join(" · ") }),
          el("small", { text: `(${gps[asset.gps_source] || ""})` })] : "위치 정보 없음"),
        el("dt", { text: "앨범" }),
        el("dd", {}, asset.tags.length ? asset.tags.map((t) => el("a", { class: "chip", href: "#/album/" + enc(t), onclick: closeViewer, text: t })) : "없음"),
        el("dt", { text: "크기" }),
        el("dd", { text: asset.width ? `${asset.width}×${asset.height}` + (asset.camera ? ` · ${asset.camera}` : "") : "-" })),
      el("p", { class: "path", text: asset.rel }),
      el("button", { class: "btn", type: "button", "data-mark-text": item.id, onclick: () => toggleMark(item.id),
        text: marks.has(item.id) ? "지울 사진에서 빼기" : "지울 사진에 담기" }), " ",
      item.kind === "photo" ? el("a", { class: "btn", href: `/api/library/original/${item.id}`, target: "_blank", text: "크게 보기" }) : null);
  } catch (error) {
    info.append(el("p", { text: error.message }));
  }
}

function closeViewer() {
  const dialog = $("#viewer");
  $("#stage").replaceChildren();
  if (dialog.open) dialog.close();
}

$("#close").addEventListener("click", closeViewer);
$("#prev").addEventListener("click", () => openViewer(Math.max(0, state.index - 1)));
$("#next").addEventListener("click", async () => {
  if (state.index + 1 >= state.items.length && state.next) await loadPage(false);
  openViewer(Math.min(state.items.length - 1, state.index + 1));
});
$("#viewer").addEventListener("close", () => $("#stage").replaceChildren());
document.addEventListener("keydown", (event) => {
  if (!$("#viewer").open) return;
  if (event.key === "ArrowLeft") $("#prev").click();
  if (event.key === "ArrowRight") $("#next").click();
  if (event.key === "Delete" || event.key === "x") toggleMark(state.items[state.index].id);
});

// People -----------------------------------------------------------------
const selection = new Set();

async function showPeople(showHidden = false) {
  state.view = "people";
  $("#months").hidden = true;
  const { people, groups } = await loadPeople(true);
  selection.clear();
  const visible = people.filter((p) => showHidden ? p.hidden : !p.hidden);
  const confirmedCount = people.filter((p) => p.confirmed && !p.hidden).length;
  const pickButtons = [
    el("button", { class: "btn", type: "button", text: "이름 붙이기", onclick: renameSelected }),
    el("button", { class: "btn", type: "button", text: "하나로 합치기", onclick: mergeSelected }),
    el("button", { class: "btn", type: "button", text: "그룹에 넣기", onclick: addToGroup }),
    el("button", { class: "btn", type: "button", text: showHidden ? "다시 보이기" : "숨기기", onclick: () => hideSelected(!showHidden) }),
  ];
  setHeader(showHidden ? "숨긴 인물" : "인물", `${visible.length}명 · 이름 확인 ${confirmedCount}명 · 카드를 눌러 고른 뒤 아래 단추를 쓰세요`, [
    ...pickButtons,
    el("a", { class: "btn", href: showHidden ? "#/people" : "#/people/hidden", text: showHidden ? "인물로" : "숨긴 인물" })]);
  const refresh = () => { for (const b of pickButtons) b.disabled = selection.size === 0; };
  refresh();
  const content = $("#content");
  content.replaceChildren();
  if (!showHidden) {
    content.append(el("h2", { class: "section-title", text: "인물 그룹" }),
      el("div", { class: "groups" }, groups.map((g) => el("div", { class: "group" },
        el("strong", { text: g.name }),
        el("div", { class: "faces" }, g.members.map((id) => personById(id)).filter(Boolean).map((p) => el("img", { src: face(p.cover), alt: p.name, title: p.name }))),
        el("div", { class: "links" },
          el("a", { class: "btn primary", href: `#/group/${g.id}`, text: "모아 보기" }),
          g.members.length > 1 ? el("a", { class: "btn", href: `#/group/${g.id}/together`, text: "다 같이 나온 사진" }) : null,
          el("button", { class: "btn", type: "button", text: "이름", onclick: async () => { const name = prompt("그룹 이름", g.name); if (name) { await api("group", { id: g.id, rename: name }); showPeople(); } } }),
          el("button", { class: "btn", type: "button", text: "지우기", onclick: async () => { if (confirm(`'${g.name}' 그룹을 지울까요? 사진과 인물은 그대로 남습니다.`)) { await api("group", { id: g.id, delete: true }); showPeople(); } } })))),
        el("button", { class: "btn", type: "button", text: "+ 새 그룹", onclick: async () => { const name = prompt("새 그룹 이름 (예: 친가, 어린이집 친구)"); if (name) { await api("group", { name, members: [...selection] }); showPeople(); } } })));
  }
  if (!showHidden) {
    const { candidates } = await api("family").catch(() => ({ candidates: [] }));
    if (candidates.length) content.append(
      el("h2", { class: "section-title", text: "가족 후보 · 자주 함께 나온 사람들" }),
      el("p", { class: "why", text: "이름 없는 인물 가운데 서로 가장 자주 함께 찍힌 둘과, 그 둘과 주로 나오는 사람을 묶었습니다. 맞으면 그룹으로 만들고 이름을 붙이세요." }),
      el("div", { class: "groups" }, candidates.map((c) => {
        const ids = c.members.map((m) => m.id);
        return el("div", { class: "group" },
          el("strong", { text: `${c.members.length}명 · 함께 ${c.together.toLocaleString()}장` }),
          el("small", { text: `우리 가족과 같이 나온 사진 ${c.withFamily.toLocaleString()}장` }),
          el("div", { class: "faces" }, c.members.map((m) => el("a", { href: `#/person/${m.id}`, title: `${m.name} · ${m.assets}장` }, el("img", { src: face(m.cover), alt: m.name })))),
          el("div", { class: "links" },
            el("a", { class: "btn primary", href: `#/together/${ids.join(",")}`, text: "모아 보기" }),
            el("button", { class: "btn", type: "button", text: "그룹으로 만들기", onclick: async () => { const name = prompt("그룹 이름 (예: 시야네, 아인이네)"); if (name) { await api("group", { name, members: ids }); showPeople(); } } })));
      })));
  }
  const frequent = visible.filter((p) => p.assets >= 8 || p.confirmed);
  const rare = visible.filter((p) => !(p.assets >= 8 || p.confirmed));
  const card = (p) => {
    const node = el("a", { class: "card", href: `#/person/${p.id}`, onclick: (event) => {
      if (event.metaKey || event.ctrlKey) return;
      event.preventDefault();
      if (selection.has(p.id)) selection.delete(p.id); else selection.add(p.id);
      node.classList.toggle("selected", selection.has(p.id));
      refresh();
    } },
    el("img", { class: "face", src: face(p.cover), loading: "lazy", alt: "" }),
    el("div", {},
      el("strong", { text: p.name + (p.confirmed ? "" : " ?") }),
      el("small", { text: `${p.assets.toLocaleString()}장 · ${period(p.first, p.last)}` }),
      el("br"),
      el("a", { href: `#/person/${p.id}`, text: "타임라인 보기 →", onclick: (e) => e.stopPropagation() })));
    return node;
  };
  content.append(el("h2", { class: "section-title", text: showHidden ? "숨긴 인물" : "자주 나오는 인물" }), el("div", { class: "cards" }, frequent.map(card)));
  if (rare.length) content.append(el("details", {}, el("summary", { class: "section-title", text: `가끔 나오는 얼굴 ${rare.length}명` }), el("div", { class: "cards" }, rare.map(card))));
}

async function renameSelected() {
  const ids = [...selection];
  const current = personById(ids[0]);
  const name = prompt(ids.length > 1 ? `고른 ${ids.length}명을 한 사람으로 합치고 붙일 이름` : "이름", current?.name.startsWith("인물 ") ? "" : current?.name);
  if (!name) return;
  if (ids.length > 1) await api("merge", { into: ids[0], ids });
  await api("person", { id: ids[0], name });
  showPeople();
}

async function mergeSelected() {
  const ids = [...selection];
  if (ids.length < 2) { alert("같은 사람인 카드를 두 장 이상 고르세요."); return; }
  const named = ids.map(personById).filter((p) => p && p.confirmed);
  const target = (named[0] || personById(ids[0])).id;
  if (!confirm(`${ids.length}명을 '${personById(target).name}' 한 사람으로 합칠까요?`)) return;
  await api("merge", { into: target, ids });
  showPeople();
}

async function addToGroup() {
  const { groups } = state.people;
  const answer = prompt(`넣을 그룹 이름을 적으세요. 없는 이름이면 새로 만듭니다.\n지금 그룹: ${groups.map((g) => g.name).join(", ")}`);
  if (!answer) return;
  const group = groups.find((g) => g.name === answer.trim());
  if (group) await api("group", { id: group.id, members: [...new Set([...group.members, ...selection])] });
  else await api("group", { name: answer.trim(), members: [...selection] });
  showPeople();
}

async function hideSelected(hidden) {
  for (const id of selection) await api("person", { id, hidden });
  showPeople(!hidden);
}

async function showHints(id) {
  state.view = "hints";
  $("#months").hidden = true;
  await loadPeople(true);
  const person = personById(id);
  const { total, faces } = await api(`hints?person=${id}`);
  const picked = new Set();
  const count = el("span", { text: "" });
  const send = async (rest) => {
    const yes = [...picked];
    const no = rest ? faces.map((f) => f.face).filter((f) => !picked.has(f)) : [];
    await api("hints", { person: id, yes, no });
    state.people = null;
    showHints(id);
  };
  const addButton = el("button", { class: "btn primary", type: "button", onclick: () => send(true) }, "고른 얼굴 넣고 나머지는 아니에요 ", count);
  const refresh = () => { count.textContent = `(${picked.size})`; };
  refresh();
  setHeader(`${person ? person.name : "인물"}일 수도 있는 얼굴`,
    `남은 후보 ${total.toLocaleString()}개 · 같은 시기 사진의 얼굴과 닮은 순서 · ${person ? person.name : "이 사람"}이 맞는 얼굴만 눌러 고르세요`,
    [addButton, el("a", { class: "btn", href: `#/person/${id}`, text: "인물로" })]);
  if (!faces.length) { $("#content").replaceChildren(el("p", { class: "empty", text: "확인할 얼굴이 더 없습니다." })); return; }
  $("#content").replaceChildren(el("div", { class: "hint-grid" }, faces.map((f) => {
    const node = el("button", { class: "hint", type: "button", title: f.day || "", onclick: () => {
      if (picked.has(f.face)) picked.delete(f.face); else picked.add(f.face);
      node.classList.toggle("selected", picked.has(f.face));
      refresh();
    } }, el("img", { src: face(f.face), loading: "lazy", alt: "" }), el("small", { text: f.day || "" }));
    return node;
  })));
}
async function showPerson(id) {
  await loadPeople();
  const person = personById(id) || (await loadPeople(true), personById(id));
  if (!person) { setHeader("인물을 찾을 수 없습니다"); $("#content").replaceChildren(); return; }
  state.birth = person.birth;
  const actions = [
    el("button", { class: "btn", type: "button", text: "이름 바꾸기", onclick: async () => { const name = prompt("이름", person.name); if (name) { await api("person", { id: person.id, name }); state.people = null; route(); } } }),
    el("button", { class: "btn", type: "button", text: "생일", onclick: async () => { const birth = prompt("생일 (예: 2000-01-31). 나이를 날짜 옆에 보여 줍니다.", person.birth || ""); if (birth !== null) { await api("person", { id: person.id, birth: birth.trim() || null }); state.people = null; route(); } } }),
    person.confirmed ? null : el("button", { class: "btn primary", type: "button", text: "이 이름이 맞아요", onclick: async () => { await api("person", { id: person.id, confirmed: true }); state.people = null; route(); } }),
    person.hints ? el("a", { class: "btn primary", href: `#/hints/${person.id}`, text: `이 사람일 수도 있는 얼굴 ${person.hints.toLocaleString()}개 확인` }) : null,
    el("a", { class: "btn", href: "#/people", text: "인물 목록" })];
  $("#subtitle").dataset.base = person.confirmed ? "한 사람의 타임라인" : "한 사람의 타임라인 · 이름은 태그에서 추정(확인 전)";
  await showTimeline({ person: id }, person.name, $("#subtitle").dataset.base, actions);
}

async function showGroup(id, together) {
  await loadPeople();
  const group = groupById(id);
  if (!group) { setHeader("그룹을 찾을 수 없습니다"); $("#content").replaceChildren(); return; }
  const names = group.members.map(personById).filter(Boolean).map((p) => p.name).join(", ");
  $("#subtitle").dataset.base = (together ? "모두 함께 나온 사진" : "한 명이라도 나온 사진") + ` · ${names}`;
  const actions = [
    together ? el("a", { class: "btn", href: `#/group/${id}`, text: "한 명이라도" }) : el("a", { class: "btn", href: `#/group/${id}/together`, text: "다 같이 나온 사진" }),
    el("a", { class: "btn", href: "#/people", text: "인물 목록" })];
  await showTimeline({ group: id, together: together ? "1" : "" }, group.name, $("#subtitle").dataset.base, actions);
}

// Places -----------------------------------------------------------------
const LEVELS = ["country", "region", "city", "local"];
function placeHash(place, upto) {
  const parts = [];
  for (const level of LEVELS) {
    parts.push(enc(place[level] || "-"));
    if (level === upto) break;
  }
  return "#/place/" + parts.join("/");
}

async function showPlaces() {
  state.view = "places";
  $("#months").hidden = true;
  const { places, unknown } = await api("places");
  const total = places.reduce((sum, p) => sum + p.n, 0);
  setHeader("장소", `위치가 있는 ${total.toLocaleString()}개 · 위치 모름 ${unknown.toLocaleString()}개 · 지명은 이 컴퓨터 안의 GeoNames 자료로 찾았습니다`, [
    el("a", { class: "btn", href: "#/place/none", text: "위치 모르는 사진" })]);
  const tree = new Map();
  for (const p of places) {
    const country = tree.get(p.country) || tree.set(p.country, { n: 0, regions: new Map(), first: p.first, last: p.last, cover: p.cover }).get(p.country);
    country.n += p.n;
    const regionKey = p.region || "-";
    const region = country.regions.get(regionKey) || country.regions.set(regionKey, { n: 0, cities: new Map() }).get(regionKey);
    region.n += p.n;
    const city = region.cities.get(p.city || "-") || region.cities.set(p.city || "-", { n: 0, locals: [], cover: p.cover, first: p.first, last: p.last }).get(p.city || "-");
    city.n += p.n;
    city.first = city.first < p.first ? city.first : p.first;
    city.last = city.last > p.last ? city.last : p.last;
    if (p.local) city.locals.push(p);
  }
  const countries = [...tree.entries()].sort((a, b) => b[1].n - a[1].n);
  const content = $("#content");
  content.replaceChildren();
  const cities = [];
  for (const [country, c] of countries) for (const [region, r] of c.regions) for (const [city, ci] of r.cities) cities.push({ country, region, city, ...ci });
  cities.sort((a, b) => b.n - a.n);
  content.append(el("h2", { class: "section-title", text: "많이 찍은 곳" }), el("div", { class: "cards" }, cities.slice(0, 12).map((c) =>
    el("a", { class: "card", href: placeHash({ country: c.country, region: c.region === "-" ? "" : c.region, city: c.city === "-" ? "" : c.city }, "city") },
      el("img", { src: c.cover ? thumb(c.cover) : "", loading: "lazy", alt: "" }),
      el("div", {}, el("strong", { text: c.city === "-" ? c.country : c.city }), el("small", { text: `${c.country === "대한민국" ? c.region : c.country} · ${c.n.toLocaleString()}개 · ${period(c.first, c.last)}` }))))));
  content.append(el("h2", { class: "section-title", text: "나라 · 지역 · 동네" }), el("div", { class: "tree" }, countries.map(([country, c]) =>
    el("details", { open: country === "대한민국" ? true : null },
      el("summary", {}, `${country} `, el("a", { href: placeHash({ country }, "country"), text: `${c.n.toLocaleString()}개 보기` })),
      [...c.regions.entries()].sort((a, b) => b[1].n - a[1].n).map(([region, r]) => el("div", {},
        region !== "-" ? el("p", {}, el("strong", { text: region }), " ", el("a", { href: placeHash({ country, region }, "region"), text: `${r.n.toLocaleString()}개` })) : null,
        el("div", { class: "row" }, [...r.cities.entries()].sort((a, b) => b[1].n - a[1].n).map(([city, ci]) =>
          el("a", { class: "chip", href: placeHash({ country, region: region === "-" ? "" : region, city: city === "-" ? "" : city }, "city"), text: `${city === "-" ? "(도시 없음)" : city} ${ci.n}` }))),
        el("div", { class: "row" }, [...r.cities.values()].flatMap((ci) => ci.locals).sort((a, b) => b.n - a.n).slice(0, 30).map((p) =>
          el("a", { class: "chip", href: placeHash(p, "local"), title: `${p.city} ${p.local}`, text: `${p.local} ${p.n}` })))))))));
}

async function showPlace(parts) {
  if (parts[0] === "none") {
    $("#subtitle").dataset.base = "사진에 위치 정보가 없고 같은 날 가까운 사진에서도 못 찾은 것";
    return showTimeline({ place: "none" }, "위치 모르는 사진", $("#subtitle").dataset.base, [el("a", { class: "btn", href: "#/places", text: "장소 목록" })]);
  }
  const query = {};
  parts.forEach((value, i) => { if (value && value !== "-") query[LEVELS[i]] = value; });
  const names = parts.filter((v) => v && v !== "-");
  $("#subtitle").dataset.base = names.slice(0, -1).reverse().join(" · ") || "장소";
  await showTimeline(query, names[names.length - 1] || "장소", $("#subtitle").dataset.base, [el("a", { class: "btn", href: "#/places", text: "장소 목록" })]);
}

// Albums -----------------------------------------------------------------
async function showAlbums() {
  state.view = "albums";
  $("#months").hidden = true;
  const [{ albums }, { trips, home }] = await Promise.all([api("albums"), api("trips")]);
  setHeader("여행 · 사건 앨범", `찾은 여행 · 나들이 ${trips.length}개 · 폴더 태그 앨범 ${albums.length}개`);
  const sections = new Map();
  for (const album of albums) {
    const [head, ...rest] = album.name.split("/");
    const key = rest.length ? head : "Memory Reel 태그";
    (sections.get(key) || sections.set(key, []).get(key)).push({ ...album, label: rest.length ? rest.join("/") : album.name });
  }
  const order = ["여행", "행사", "결혼식"];
  const keys = [...sections.keys()].sort((a, b) => (order.indexOf(a) + 1 || 9) - (order.indexOf(b) + 1 || 9));
  const tripCards = trips.length ? [
    el("h2", { class: "section-title", text: "찾은 여행 · 나들이" }),
    el("p", { class: "why", text: `집(${home})에서 40 km 넘게 떨어진 곳에서 찍은 날을 이어 묶었습니다. 사진 위치와 날짜로 자동으로 찾습니다.` }),
    el("div", { class: "cards" }, trips.map((t) =>
      el("a", { class: "card", href: `#/trip/${t.first}/${t.last}/${enc(t.title)}` },
        el("img", { src: thumb(t.cover), loading: "lazy", alt: "" }),
        el("div", {}, el("strong", { text: t.title }),
          el("small", { text: `${t.first.slice(5).replace("-", ".")}${t.days > 1 ? "–" + t.last.slice(5).replace("-", ".") : ""} · ${t.days}일 · ${t.count.toLocaleString()}개` })))))] : [];
  $("#content").replaceChildren(...tripCards, ...keys.flatMap((key) => [
    el("h2", { class: "section-title", text: key }),
    el("div", { class: "cards" }, sections.get(key).map((a) =>
      el("a", { class: "card", href: "#/album/" + enc(a.name) },
        el("img", { src: a.cover ? thumb(a.cover) : "", loading: "lazy", alt: "" }),
        el("div", {}, el("strong", { text: a.label }), el("small", { text: `${a.n.toLocaleString()}개 · ${period(a.first, a.last)}` })))))]));
}

async function showAlbum(name) {
  $("#subtitle").dataset.base = "앨범";
  await showTimeline({ tag: name, order: "oldest" }, name.split("/").pop(), "앨범", [el("a", { class: "btn", href: "#/albums", text: "앨범 목록" })]);
}

// Photos to remove -------------------------------------------------------
const marks = new Set();

function trashIcon() {
  const make = (tag, attrs) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
  };
  const icon = make("svg", { viewBox: "0 0 24 24", width: 16, height: 16, fill: "none", stroke: "currentColor",
    "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" });
  icon.append(make("path", { d: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5" }));
  return icon;
}

function markButton(id, name) {
  return el("button", { class: "mark", type: "button", "data-mark": id, "aria-pressed": String(marks.has(id)),
    "aria-label": `지울 사진에 담기: ${name}`, title: "지울 사진에 담기", onclick: () => toggleMark(id) }, trashIcon());
}

async function toggleMark(id) {
  const marked = !marks.has(id);
  try {
    await api("trash/mark", { ids: [id], marked });
  } catch (error) {
    alert(error.message);
    return;
  }
  if (marked) marks.add(id); else marks.delete(id);
  for (const node of document.querySelectorAll(`[data-mark="${id}"]`)) node.setAttribute("aria-pressed", String(marked));
  for (const node of document.querySelectorAll(`[data-mark-text="${id}"]`)) node.textContent = marked ? "지울 사진에서 빼기" : "지울 사진에 담기";
  showMarkCount();
}

function showMarkCount() {
  const count = marks.size ? ` ${marks.size.toLocaleString()}` : "";
  $('[data-view="trash"]').textContent = "지울 사진" + count;
  for (const node of document.querySelectorAll("[data-mark-tab]")) node.textContent = "담은 것" + count;
}

async function loadTrash() {
  const data = await api("trash");
  marks.clear();
  for (const id of data.markedIds) marks.add(id);
  showMarkCount();
  return data;
}

// A few at a time, so that moving large videos does not outlast the proxy's time limit.
async function trashAll(action, ids) {
  const errors = [];
  try {
    for (let i = 0; i < ids.length; i += 5) errors.push(...(await api("trash/" + action, { ids: ids.slice(i, i + 5) })).errors);
  } catch (error) {
    errors.push({ error: error.message });
  }
  if (errors.length) alert(`처리하지 못한 것 ${errors.length}개\n${errors.slice(0, 3).map((e) => e.error).join("\n")}`);
  route();
}

async function showTrash(tab) {
  const data = await loadTrash();
  const link = (name, text) => el("a", { class: "btn" + (tab === name ? " primary" : ""), href: "#/trash" + (name ? "/" + name : ""),
    "data-mark-tab": name ? null : true, text });
  const tabs = [link("", "담은 것"), link("noface", `얼굴 없는 휴대폰 사진 ${data.noface.toLocaleString()}`),
    link("capture", `화면 캡처 · 받은 그림 ${data.capture.toLocaleString()}`), link("bin", `휴지통 ${data.trash.length.toLocaleString()}`)];
  if (tab === "bin") return showBin(data, tabs);
  const remove = tab ? null : el("button", { class: "btn danger", type: "button", disabled: !data.marked || !data.writable,
    text: "담은 것 모두 휴지통으로", onclick: () => {
      if (confirm(`${marks.size}개의 원본을 사진 폴더에서 휴지통으로 옮기고 색인에서 뺄까요? 휴지통에서 되돌릴 수 있습니다.`)) trashAll("remove", [...marks]);
    } });
  const base = tab === "noface" ? "얼굴을 찾지 못했고 앨범에도 없는 휴대폰 사진입니다. 풍경도 섞여 있으니 지울 것만 골라 담으세요"
    : tab === "capture" ? "PNG · 화면 캡처 · 카카오톡으로 받은 그림입니다. 지울 것만 골라 담으세요"
    : data.writable ? "휴지통으로 옮기기 전에 모두 지울 사진인지 확인하세요" : "지금은 보고 담을 수만 있습니다 · 사진을 옮기는 서비스가 꺼져 있습니다";
  $("#subtitle").dataset.base = base;
  await showTimeline({ trash: tab || "marked" }, "지울 사진", base, [...tabs, remove].filter(Boolean));
  showMarkCount();
}

function showBin(data, tabs) {
  state.view = "bin";
  state.items = [];
  state.next = null;
  $("#months").hidden = true;
  const bytes = data.trash.reduce((sum, t) => sum + t.size, 0);
  const ripe = data.trash.filter((t) => new Date(t.purgeFrom) <= new Date());
  const purge = (items, label) => {
    if (confirm(`${label}을 영구 삭제할까요? 원본 파일이 지워지고 되돌릴 수 없습니다.`)) trashAll("purge", items.map((t) => t.id));
  };
  setHeader("지울 사진", `휴지통 ${data.trash.length.toLocaleString()}개 · ${(bytes / 1e6).toFixed(1)}MB · 사진 폴더와 색인에서 이미 빠졌습니다 · 7일 뒤부터 영구 삭제할 수 있습니다`, [...tabs,
    data.trash.length ? el("button", { class: "btn danger", type: "button", disabled: !data.writable || !ripe.length, text: `7일 지난 것 영구 삭제 ${ripe.length.toLocaleString()}`,
      onclick: () => purge(ripe, `7일 지난 ${ripe.length}개`) }) : null].filter(Boolean));
  $("#content").replaceChildren(data.trash.length ? el("div", { class: "cards" }, data.trash.map((t) =>
    el("div", { class: "card" }, el("img", { src: thumb(t.id), loading: "lazy", alt: "" }),
      el("div", {}, el("strong", { text: t.name }), el("small", { text: `${t.rel} · ${(t.size / 1e6).toFixed(1)}MB` }),
        el("p", { class: "row" },
          el("button", { class: "btn", type: "button", disabled: !data.writable, text: "되돌리기", onclick: () => trashAll("restore", [t.id]) }), " ",
          el("button", { class: "btn danger", type: "button", disabled: !data.writable || !ripe.includes(t), title: ripe.includes(t) ? null : `${t.purgeFrom.slice(0, 10)}부터 영구 삭제할 수 있습니다`, text: "영구 삭제", onclick: () => purge([t], t.name) })))))) : el("p", { class: "empty", text: "휴지통이 비어 있습니다." }));
}

// Work done by the AI agent ----------------------------------------------
const WORK_STATE = { todo: "대기", doing: "하는 중", done: "끝남", failed: "멈춤" };
const when = (iso) => new Date(iso).toLocaleString("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "medium", timeStyle: "short" });
let workTimer;

async function showWorkList() {
  state.view = "work";
  $("#months").hidden = true;
  const { jobs } = await api("work");
  setHeader("AI 작업", "대화로 시킨 일을 AI가 하고, 여기에는 과정과 결과가 보입니다");
  $("#content").replaceChildren(jobs.length ? el("div", { class: "cards wide" }, jobs.map((j) =>
    el("a", { class: "card", href: "#/work/" + j.name },
      j.cover ? el("img", { src: thumb(j.cover), alt: "" }) : null,
      el("div", {}, el("strong", { text: j.title }), el("small", { text: `${WORK_STATE[j.status]} · ${j.photos.toLocaleString()}장 · ${when(j.updated)}` }),
        j.request ? el("p", { class: "ask", text: j.request }) : null)))) : el("p", { class: "empty", text: "아직 AI가 한 작업이 없습니다." }));
}

function drawWork(job) {
  state.items = [];
  state.next = null;
  setHeader(job.title, `${WORK_STATE[job.status || "doing"]} · ${when(job.updated)}`, [el("a", { class: "btn", href: "#/work", text: "작업 목록" })]);
  const groups = job.groups || [];
  $("#content").replaceChildren(
    ...(job.request ? [el("p", { class: "ask big", text: job.request })] : []),
    ...(job.video ? [el("video", { class: "result", src: "/api/video/" + job.video, controls: true, playsinline: true, preload: "metadata" })] : []),
    el("ol", { class: "steps" }, (job.steps || []).map((s) => el("li", { class: s.state }, el("strong", { text: s.name }), el("span", { text: WORK_STATE[s.state] }), el("small", { text: s.note || "" })))),
    el("nav", { class: "jumps" }, groups.map((g, i) => el("button", { class: "btn", type: "button", text: `${g.title} ${g.items.length}`, onclick: () => document.getElementById("work-" + i).scrollIntoView({ behavior: "smooth" }) }))),
    ...groups.flatMap((g, i) => [
      el("h2", { class: "section-title", id: "work-" + i, text: `${g.title} · ${g.items.length}장` }),
      g.note ? el("p", { class: "why", text: g.note }) : null,
      el("div", { class: "grid reasons" }, g.items.map((item) => {
        const index = state.items.push({ id: item.id, kind: item.kind || "photo", name: item.label || "", day: item.day || "2000-01-01" }) - 1;
        return el("figure", {}, el("button", { class: "tile", type: "button", onclick: () => openViewer(index) },
          el("img", { src: thumb(item.id), loading: "lazy", alt: item.label || "" })),
          el("figcaption", {}, item.label ? el("strong", { text: item.label }) : null, el("small", { text: item.why || "" })));
      }))].filter(Boolean)),
    ...((job.log || []).length ? [el("details", { class: "log" }, el("summary", { text: "작업 기록" }), el("pre", { text: job.log.join("\n") }))] : []));
}

async function showWork(name) {
  state.view = "work";
  $("#months").hidden = true;
  let shown = "";
  const refresh = async () => {
    const job = await api("work/" + name);
    if (location.hash !== "#/work/" + name) return;
    if (job.updated !== shown) { shown = job.updated; drawWork(job); }
    workTimer = setTimeout(() => refresh().catch(() => {}), 3000);
  };
  await refresh();
}

// Production templates: what the agent can make, read-only ------------------
async function showTemplates() {
  state.view = "templates";
  $("#months").hidden = true;
  const { templates } = await api("templates");
  setHeader("제작 템플릿", "AI에게 말로 시키면 이 순서로 만듭니다. 고른 템플릿과 바꿀 점을 대화에서 알려 주세요");
  $("#content").replaceChildren(...templates.map((t) => {
    const copy = el("button", { class: "btn", type: "button", text: "말 복사",
      onclick: async () => { await navigator.clipboard.writeText(t.ask).catch(() => {}); copy.textContent = "복사함"; } });
    return el("article", { class: "template", id: "template-" + t.id },
      el("h2", { class: "section-title", text: t.title }),
      el("p", { class: "why", text: t.summary }),
      el("h3", { text: "예상 결과" }),
      el("table", { class: "results" },
        el("thead", {}, el("tr", {}, ["결과물", "화면 비율", "길이", "화질", "음악"].map((h) => el("th", { text: h })))),
        el("tbody", {}, t.results.map((r) => el("tr", {}, [r.name, r.ratio, r.length, r.quality, r.music].map((v) => el("td", { text: v })))))),
      el("h3", { text: "제작 순서와 도구" }),
      el("ol", { class: "steps" }, t.steps.map((s) => el("li", { class: "done" }, el("strong", { text: s.name }), el("small", { text: s.tool })))),
      el("h3", { text: "예시" }),
      el("ul", { class: "examples" }, t.examples.map((e) => el("li", {},
        e.href ? el("a", { href: e.href, text: e.title }) : el("strong", { text: e.title }),
        el("small", { text: " · " + e.note })))),
      el("h3", { text: "AI에게 이렇게 말하세요" }),
      el("p", { class: "ask big", text: t.ask }), copy);
  }));
}

// Routing ----------------------------------------------------------------
async function route() {
  clearTimeout(workTimer);
  closeViewer();
  state.birth = null;
  $("#subtitle").dataset.base = "";
  const parts = location.hash.replace(/^#\/?/, "").split("/").map((p) => decodeURIComponent(p));
  const [view, ...rest] = parts;
  window.scrollTo(0, 0);
  try {
    if (view === "people") { setNav("people"); return await showPeople(rest[0] === "hidden"); }
    if (view === "person") { setNav("people"); return await showPerson(rest[0]); }
    if (view === "group") { setNav("people"); return await showGroup(rest[0], rest[1] === "together"); }
    if (view === "places") { setNav("places"); return await showPlaces(); }
    if (view === "place") { setNav("places"); return await showPlace(rest); }
    if (view === "albums") { setNav("albums"); return await showAlbums(); }
    if (view === "album") { setNav("albums"); return await showAlbum(rest.join("/")); }
    if (view === "hints") { setNav("people"); return await showHints(Number(rest[0])); }
    if (view === "trip") { setNav("albums"); return await showTimeline({ from: rest[0], to: rest[1] }, rest[2] || "여행", `${rest[0]} – ${rest[1]}`, [el("a", { class: "btn", href: "#/albums", text: "여행 · 앨범 목록" })]); }
    if (view === "together") { setNav("people"); return await showTimeline({ people: rest[0] }, "함께 자주 나온 사람들", "이 사람들 중 누구라도 나온 사진", [el("a", { class: "btn", href: "#/people", text: "인물" })]); }
    if (view === "templates") { setNav("templates"); return await showTemplates(); }
    if (view === "work") { setNav("work"); return rest[0] ? await showWork(rest[0]) : await showWorkList(); }
    if (view === "trash") { setNav("trash"); return await showTrash(rest[0] || ""); }
    setNav("timeline");
    $("#subtitle").dataset.base = "모든 사진과 동영상";
    await showTimeline({}, "타임라인", "모든 사진과 동영상");
  } catch (error) {
    $("#content").replaceChildren(el("p", { class: "empty", text: error.message }));
  }
}

async function start() {
  const summary = await api("summary").catch((error) => ({ error: error.message }));
  state.token = summary.token || "";
  if (!summary.ready) {
    // 색인이 없어도 제작 템플릿은 볼 수 있다.
    const notReady = () => {
      if (location.hash.startsWith("#/templates")) { setNav("templates"); return showTemplates().catch(() => {}); }
      setNav("");
      $("#content").replaceChildren();
      setHeader("새 색인이 아직 없습니다", summary.error || "색인을 만든 뒤 다시 열어 주세요.");
    };
    window.addEventListener("hashchange", notReady);
    notReady();
    return;
  }
  $("#summary").textContent = `사진 ${summary.photos.toLocaleString()} · 동영상 ${summary.videos.toLocaleString()} · 인물 ${summary.persons} · 장소 ${summary.places} · 앨범 ${summary.albums}` + (summary.built ? ` · 색인 ${summary.built.slice(0, 10)}` : "");
  await loadTrash();
  window.addEventListener("hashchange", route);
  route();
}

start();
