/* Photo sorter dashboard. Plain JS, no build step.
   Modes: setup -> running -> preview -> moving -> done, plus undoing.
   Every API call carries the page's key from <meta name="ps-token">; pictures carry it as ?t=. */
const TOKEN = (document.querySelector('meta[name="ps-token"]') || {}).content || "";
const PHASES = ["scan", "library", "label", "compare", "plan"];
const PHASE_SHORT = { scan: "Scan", library: "Sorted folder", label: "Label", compare: "Compare", plan: "Plan" };
const PHASE_LONG = { scan: "Looking at every file", library: "Checking the sorted folder", label: "Sorting photos into folders",
  compare: "Finding copies and blurry shots", plan: "Making the preview" };
const REVIEW = { _duplicates: "_Review\\duplicates", _blurry: "_Review\\blurry" };
const SPREAD_MS = 6000;      // labels arriving at once still fly in over a few seconds
const MAX_FLYING = 140;      // more than this at once lands directly, to spare the graphics chip
const SAMPLE = 200;

const $ = id => document.getElementById(id);
const fmt = n => Math.round(n).toLocaleString("en-US");
const size = b => b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : b >= 1e6 ? Math.round(b / 1e6) + " MB" : b > 0 ? Math.max(1, Math.round(b / 1e3)) + " KB" : "0 MB";
const plural = (n, one, many) => `${fmt(n)} ${n === 1 ? one : many || one + "s"}`;
const tilde = p => (p || "").replace(/^[A-Za-z]:\\Users\\[^\\]+/, "~");
const base = p => (p || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p || "";
const withKey = url => url + (url.includes("?") ? "&" : "?") + "t=" + encodeURIComponent(TOKEN);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k.startsWith("aria-")) e.setAttribute(k, String(v));
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
};

/* Why a file was left where it is, in plain words. */
const REASONS = {
  "online only": "only in OneDrive online",
  "locked": "open in another program",
  "unreadable": "could not be read",
  "no access": "no permission to read it",
  "partner skipped": "the file that goes with it was skipped",
  "too large": "too large",
  "tiny image": "a tiny image, like an icon",
  "couldn't open": "could not be opened as a picture",
  "link": "a shortcut or link, not a file",
  "hidden": "hidden or system file",
  "program folder": "inside a program folder",
  "code project": "inside a code project",
  "already sorted": "in a folder that was already sorted",
  "other sync folder": "inside another sync folder",
  "excluded": "inside the sorted folder",
  "changed since the scan": "changed since the scan",
  "missing": "no longer there",
};
const plain = r => REASONS[r] || r || "no reason given";

/* lucide icons, inlined */
const ICONS = {
  images: '<rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3"/>',
  pencil: '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>',
  folder: '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
  left: '<path d="m15 18-6-6 6-6"/>', right: '<path d="m9 18 6-6-6-6"/>', down: '<path d="m6 9 6 6 6-6"/>',
  reveal: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
  clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
  arrow: '<path d="M5 12h14"/><path d="m12 5 7 7-7 7"/>',
  undo: '<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"/>',
  alert: '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/>',
};
const svg = n => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[n]}</svg>`;
const icon = n => { const s = el("span", { "data-icon": n }); s.innerHTML = svg(n); return s; };
const paintIcons = (root = document) => root.querySelectorAll("[data-icon]").forEach(e => { if (!e.firstChild) e.innerHTML = svg(e.dataset.icon); });
function toast(t) { const e = $("toast"); e.textContent = t; e.classList.add("on"); clearTimeout(e.t); e.t = setTimeout(() => e.classList.remove("on"), 4200); }
const reducedMotion = () => document.documentElement.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;

/* ---------- the 3D view (stage3d.js). Without WebGL the flat card board does its work. ---------- */
let stage = null;
function flat(why) {  // one way into the flat board: a failed import, no WebGL, or a lost context
  if (why) console.warn("3D view off:", why);
  if (stage) { try { stage.dispose(); } catch (e) {} }
  stage = null;
  document.body.classList.remove("has3d");
}
function stackGroups() {
  const order = [...cats.filter(c => c.kind === "photo"), ...cats.filter(c => c.kind === "video"), catBy._duplicates, catBy._blurry];
  return order.filter(c => c && c.landed && c.landed.length).map(c => {
    const n = c.landed.length, videos = c.landed.filter(it => it.kind === "video").length;
    const noun = videos === n ? plural(n, "video") : videos ? plural(n, "item") : plural(n, "photo");
    return { key: c.key, label: c.label, note: noun, count: n, urls: c.landed.slice(-4).reverse().map(it => it.src) };
  });
}
function syncStage(fly) {
  if (!stage) return;
  document.body.classList.add("has3d");
  if (mode === "setup") stage.cloud(pick.peek && pick.peek.previews.length ? pick.peek.previews.map(withKey) : null);
  else if (mode === "preview" || mode === "done") stage.stacks(stackGroups(), { fly: !!fly });
  else stage.hide();
}
function openStack(key) {  // the card is looked up when clicked: a reassign rebuilds them
  const c = shown.find(x => x.key === key);
  if (c) openFolder(c);
}
import("./stage3d.js").then(m => {
  try {
    stage = m.createStage({ canvas: $("gl"), layer: $("stacks"), onOpen: openStack, still: reducedMotion, onLost: () => flat("context lost") });
  } catch (e) { return flat(e && e.message); }
  if (mode !== "loading") syncStage(mode === "done" || mode === "preview");
}).catch(e => flat(e && e.message));

/* ---------- talking to the server ---------- */
async function api(path, body, quiet) {
  const opt = { headers: { "X-PS-Token": TOKEN }, cache: "no-store" };
  if (body !== undefined) { opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(path, opt); }
  catch (e) { if (!quiet) toast("The app is not answering. Start it again with start.bat."); throw e; }
  let j = null;
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) {
    const msg = (j && j.error) || "Something went wrong.";
    if (!quiet) toast(msg);
    const err = new Error(msg); err.status = r.status; throw err;
  }
  return j;
}

/* ---------- state ---------- */
let S = {};                   // the server's state
let mode = "loading";         // setup | running | preview | moving | done | undoing
let cats = [], catBy = {}, items = [], byId = {};
let plan = null, summary = null, doneInfo = null;
const pick = { source: null, library: null, peek: null, sample: false, typing: null, peeking: false };
const stats = { photos: 0, videos: 0, dupes: 0, blurry: 0, aside: 0 };
const queue = [], queued = new Set(), flown = new Set();
let tiles = [], aliveTiles = 0, flying = 0, landed = 0, finishing = false;

function setCats(c) {
  cats = (c || []).filter(x => x && x.key);
  catBy = Object.fromEntries(cats.map(x => [x.key, x]));
  catBy._duplicates = { key: "_duplicates", label: "Duplicates", kind: "review", note: "exact copies and similar shots" };
  catBy._blurry = { key: "_blurry", label: "Blurry", kind: "review", note: "strongly blurred photos" };
  $("k-ftotal").textContent = cats.length;
}
const cardKey = pi => pi.folder === REVIEW._duplicates ? "_duplicates" : pi.folder === REVIEW._blurry ? "_blurry" : pi.category;
const bytesOf = it => it.pi ? it.pi.files.reduce((s, f) => s + (f.bytes || 0), 0) : it.bytes || 0;

function makeItem(r) {
  return { id: r.id, name: r.name, path: r.path, kind: r.kind, bytes: r.bytes || 0, duration: r.duration || 0,
    key: null, pi: null, mini: withKey(`/media/mini/${r.id}.jpg`), src: withKey(`/media/thumbs/${r.id}.jpg`) };
}
async function loadInventory() {
  const inv = await api("/api/inventory", undefined, true).catch(() => null);
  items = ((inv && inv.files) || []).filter(r => r && r.companion_of == null).map(makeItem);
  byId = Object.fromEntries(items.map(it => [it.id, it]));
  return inv;
}
function usePlan(p) {
  plan = p.plan; summary = p.summary;
  for (const it of items) { it.key = null; it.pi = null; }  // only planned files are shown from here on
  for (const pi of (plan ? plan.items : [])) {
    const it = byId[pi.id];
    if (it) { it.pi = pi; it.key = cardKey(pi); }
  }
}
function miniImg(it) {  // small copy for the animation; falls back to the bigger preview
  const img = el("img", { src: it.mini, alt: "" });
  img.onerror = () => { img.onerror = null; img.src = it.src; };
  return img;
}

/* ---------- header ---------- */
function setPill(kind, text) {
  $("pill").querySelector(".dot").className = "dot" + (kind ? " " + kind : "");
  $("pilltext").textContent = text;
}
const TITLES = { setup: "Sort a folder", running: "Sorting", preview: "Preview of", moving: "Moving", done: "Sorted", undoing: "Putting back" };
function setHeader() {
  const src = mode === "setup" ? pick.source : (plan && plan.source) || S.settings && S.settings.source;
  const lib = mode === "setup" ? pick.library : (plan && plan.library) || S.settings && S.settings.library;
  $("title").textContent = mode === "setup" || mode === "loading" || !src ? (mode === "loading" ? "Photo sorter" : TITLES.setup) : `${TITLES[mode]} ${base(src)}`;
  $("source").textContent = src ? tilde(src) + (lib ? `  →  ${tilde(lib)}` : "") : "";
  $("source").title = src ? src + (lib ? "  →  " + lib : "") : "";
  $("total").hidden = !items.length || mode === "setup";
  $("total").textContent = fmt(items.length);
  $("btnHistory").hidden = !(S.runs && S.runs.length);
  const busy = ["running", "moving", "undoing"].includes(mode) || (S.job && S.job.running);
  $("btnFolders").disabled = busy || mode === "preview";
  $("btnFolders").title = mode === "preview" ? "Start over or move the files first; the preview uses the folders it was made with." : busy ? "Wait until this finishes." : "";
  $("sample").hidden = !S.test;
  const word = { running: "so far", preview: "to folders", done: "moved" }[mode] || "in folders";
  $("k-photos-s").textContent = $("k-videos-s").textContent = word;
  $("k-checked-s").textContent = items.length && mode !== "setup" ? size(items.reduce((s, r) => s + r.bytes, 0)) + " in total" : "photos and videos";
  document.body.dataset.mode = mode;
}

/* ---------- folder cards ---------- */
function card(c) {
  const wide = c.kind === "review";
  const e = el("button", { class: "card" + (wide ? " wide review" : ""), onclick: () => openFolder(c), "aria-label": c.label },
    el("div", { class: "ch" }, el("span", { class: "name" }, c.label), el("span", { class: "mx-count" }, "0")),
    el("div", { class: "grid" }, Array.from({ length: wide ? 24 : 12 }, () => el("div", { class: "slot" }))));
  Object.assign(c, { el: e, badge: e.querySelector(".mx-count"), slots: [...e.querySelectorAll(".slot")], queued: 0, landed: [] });
  return e;
}
let shown = [];  // the cards on the board, which keep their own landed lists
function buildCards() {
  shown = [...cats, catBy._duplicates, catBy._blurry];
  $("photos").replaceChildren(...cats.filter(c => c.kind === "photo").map(card));
  $("videos").replaceChildren(...cats.filter(c => c.kind === "video").map(card));
  $("review").replaceChildren(card(catBy._duplicates), card(catBy._blurry));
  Object.assign(stats, { photos: 0, videos: 0, dupes: 0, blurry: 0, aside: 0 });
  landed = 0;
  flown.clear();
}
function targetOf(it) {
  if (catBy[it.key]) return catBy[it.key];
  const own = cats.filter(c => c.kind === it.kind);  // a folder that is gone: the last of its kind catches it
  return own[own.length - 1] || catBy._duplicates;
}

/* ---------- sphere ---------- */
let rot = 0;
function buildSphere(makers) {
  $("sphere").replaceChildren();
  tiles = [];
  const T = Math.min(makers.length, 320), golden = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < T; i++) {
    const y = 1 - (i / Math.max(1, T - 1)) * 2, r = Math.sqrt(1 - y * y), th = golden * i;
    const img = makers[i]();
    $("sphere").append(img);
    tiles.push({ el: img, x: Math.cos(th) * r, y, z: Math.sin(th) * r, left: 0, sx: 0, sy: 0, s: 1, alive: true });
  }
  aliveTiles = tiles.length;
  drawSphere(0);
  kick();
}
function clearSphere() { $("sphere").replaceChildren(); tiles = []; aliveTiles = 0; }
function killTile(t) { if (t.alive) { t.alive = false; aliveTiles--; t.el.style.opacity = 0; } }
function sphereFromItems() {
  const order = shuffle(items.map((_, i) => i));
  buildSphere(order.slice(0, 320).map(i => () => miniImg(items[i])));
  order.forEach((idx, k) => { if (tiles.length) { const t = tiles[k % tiles.length]; t.left++; items[idx].tile = t; } });
}
function geom() {
  const r = $("stage").getBoundingClientRect();
  const lift = mode === "running" ? 0.42 : 0.5;
  return { cx: r.left + r.width / 2, cy: r.top + r.height * lift, R: Math.min(r.width, r.height) * (mode === "running" ? 0.32 : 0.36) };
}
function drawSphere(dt) {
  if (!aliveTiles) return;
  rot += dt * 0.00035;
  const tilt = reducedMotion() ? 0.2 : Math.sin(performance.now() / 4000) * 0.35;
  const { cx, cy, R } = geom();
  const ca = Math.cos(rot), sa = Math.sin(rot), cb = Math.cos(tilt), sb = Math.sin(tilt);
  for (const t of tiles) {
    if (!t.alive) continue;
    const x = t.x * ca + t.z * sa; let z = -t.x * sa + t.z * ca;
    const y = t.y * cb - z * sb; z = t.y * sb + z * cb;
    const depth = (z + 1) / 2;
    t.s = 0.45 + depth * 0.75; t.sx = cx + x * R; t.sy = cy + y * R;
    t.el.style.transform = `translate3d(${(t.sx - 14).toFixed(1)}px,${(t.sy - 14).toFixed(1)}px,0) scale(${t.s.toFixed(3)})`;
    t.el.style.opacity = (0.2 + depth * 0.8).toFixed(2);
    t.el.style.zIndex = Math.round(depth * 100);
  }
}

/* ---------- flying into folders ---------- */
function enqueue(it) { if (!flown.has(it.id) && !queued.has(it.id)) { queued.add(it.id); queue.push(it); } }
function release(it) {
  queued.delete(it.id);
  if (flown.has(it.id)) return;
  flown.add(it.id);
  const c = targetOf(it);
  const t = it.tile;
  if (t && t.alive && --t.left <= 0) killTile(t);
  if (reducedMotion() || flying >= MAX_FLYING || !t) { land(it, c, true); return; }
  const to = c.slots[c.queued++ % c.slots.length].getBoundingClientRect();
  const s = 28 * (t.s || 1), img = miniImg(it);
  img.style.width = img.style.height = s + "px";
  $("fly").append(img);
  flying++;
  const mx = (t.sx + to.left) / 2 + (Math.random() - .5) * 120, my = (t.sy + to.top) / 2 - 60 - Math.random() * 80;
  const a = img.animate([
    { transform: `translate3d(${t.sx - s / 2}px,${t.sy - s / 2}px,0) scale(1)` },
    { transform: `translate3d(${mx - s / 2}px,${my - s / 2}px,0) scale(1.2) rotate(${(Math.random() - .5) * 50}deg)`, offset: .45 },
    { transform: `translate3d(${to.left}px,${to.top}px,0) scale(${to.width / s})` },
  ], { duration: 650 + Math.random() * 400, easing: "cubic-bezier(.55,0,.25,1)" });
  a.onfinish = a.oncancel = () => { img.remove(); flying--; land(it, c, true); };
}
function land(it, c, live) {
  c.landed.push(it);
  if (live) {
    const recent = c.landed.slice(-c.slots.length).reverse();
    c.slots.forEach((s, i) => { const w = recent[i]; if (w && s.dataset.id !== String(w.id)) { s.dataset.id = w.id; s.replaceChildren(miniImg(w)); } });
    c.badge.classList.remove("pop"); void c.badge.offsetWidth; c.badge.classList.add("pop");
    c.el.classList.add("hit"); clearTimeout(c.hitT); c.hitT = setTimeout(() => c.el.classList.remove("hit"), 260);
  }
  c.badge.textContent = fmt(c.landed.length); c.badge.classList.add("on");
  if (c.key === "_duplicates") { stats.dupes++; stats.aside += bytesOf(it); }
  else if (c.key === "_blurry") { stats.blurry++; stats.aside += bytesOf(it); }
  else if (it.kind === "video") stats.videos++; else stats.photos++;
  landed++;
  if (live) { scheduleStats(); checkFinish(); }
}
function fillStatic() {  // the board without animation: every planned item in its card
  buildCards();
  clearSphere();
  $("fly").replaceChildren(); flying = 0; queue.length = 0; queued.clear();
  items.forEach(it => { if (it.key) { flown.add(it.id); land(it, targetOf(it), false); } });
  shown.forEach(c => {
    const recent = c.landed.slice(-c.slots.length).reverse();
    c.slots.forEach((s, i) => { s.dataset.id = recent[i] ? recent[i].id : ""; s.replaceChildren(...(recent[i] ? [miniImg(recent[i])] : [])); });
  });
  updateStats();
}

/* ---------- the frame loop: runs only while something moves and the tab is shown ---------- */
let rafId = 0, last = 0, budget = 0;
const sphereMoving = () => aliveTiles > 0 && !reducedMotion() && ["setup", "running"].includes(mode);
const wantFrames = () => !document.hidden && (queue.length > 0 || sphereMoving());
function kick() {
  if (reducedMotion()) { while (queue.length) release(queue.shift()); drawSphere(0); return; }
  if (!rafId && wantFrames()) { last = performance.now(); rafId = requestAnimationFrame(tick); }
}
function tick(now) {
  rafId = 0;
  const dt = Math.min(now - last, 50); last = now;
  if (sphereMoving()) drawSphere(dt);
  if (queue.length) {  // labels arrive in batches: spread them out so it flows
    budget += dt * Math.max(items.length / SPREAD_MS, 0.02);
    while (budget >= 1 && queue.length) { release(queue.shift()); budget--; }
    if (!queue.length) budget = 0;
  }
  if (wantFrames()) rafId = requestAnimationFrame(tick);
}
document.addEventListener("visibilitychange", kick);
addEventListener("resize", () => { if (!rafId) drawSphere(0); });

/* ---------- counters ---------- */
let statsT = 0;
function scheduleStats() { if (!statsT) statsT = setTimeout(() => { statsT = 0; updateStats(); }, 120); }
function progress() {
  const j = S.job || {};
  if (mode === "running") {
    const i = Math.max(0, PHASES.indexOf(j.phase));
    return j.running ? (i + (j.total ? j.done / j.total : 0)) / PHASES.length : 1;
  }
  if (mode === "moving" || mode === "undoing") return j.total ? j.done / j.total : 0;
  return ["preview", "done"].includes(mode) && items.length ? 1 : 0;
}
function updateStats() {
  const j = S.job || {};
  const scanning = mode === "running" && j.phase === "scan" && j.running;
  $("k-checked").textContent = fmt(scanning ? j.done : items.length);
  $("k-photos").textContent = fmt(stats.photos);
  $("k-videos").textContent = fmt(stats.videos);
  $("k-folders").textContent = cats.filter(c => c.landed && c.landed.length).length;
  $("k-dupes").textContent = fmt(stats.dupes);
  $("k-dupes-s").textContent = stats.blurry ? `${plural(stats.blurry, "blurry photo")} too` : "exact and similar";
  $("k-aside").textContent = size(stats.aside);
  $("pcount").textContent = fmt(stats.photos);
  $("vcount").textContent = fmt(stats.videos);
  $("rcount").textContent = fmt(stats.dupes + stats.blurry);
  $("bar").style.width = (progress() * 100).toFixed(1) + "%";
}
const ease = x => x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
function countUp(e, to, ms) {
  if (reducedMotion()) { e.textContent = fmt(to); return; }
  const s = performance.now();
  (function f(n) { const p = Math.min(1, (n - s) / ms); e.textContent = fmt(to * ease(p)); if (p < 1) requestAnimationFrame(f); })(s);
}
function confetti() {
  if (reducedMotion()) return;
  const cv = $("confetti"), ctx = cv.getContext("2d"), dpr = devicePixelRatio || 1;
  cv.width = innerWidth * dpr; cv.height = innerHeight * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const css = getComputedStyle(document.documentElement);
  const cols = ["--bronze", "--bronze-hi", "--ivory", "--stone"].map(v => css.getPropertyValue(v).trim());
  const board = $("stage").getBoundingClientRect().width > 0;  // over the stacks there is no board
  const { cx, cy } = board ? geom() : { cx: innerWidth / 2, cy: innerHeight * .5 }, s = performance.now();
  const ps = Array.from({ length: 200 }, () => ({ x: cx, y: cy - 40, vx: (Math.random() - .5) * 14, vy: -Math.random() * 13 - 3,
    w: 5 + Math.random() * 5, h: 3 + Math.random() * 4, r: Math.random() * 6, vr: (Math.random() - .5) * .3, c: cols[Math.floor(Math.random() * cols.length)] }));
  (function f(n) {
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    const a = Math.max(0, 1 - (n - s) / 3200);
    ps.forEach(p => { p.vy += .32; p.vx *= .985; p.x += p.vx; p.y += p.vy; p.r += p.vr;
      ctx.save(); ctx.translate(p.x, p.y); ctx.rotate(p.r); ctx.globalAlpha = a; ctx.fillStyle = p.c; ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h); ctx.restore(); });
    if (a > 0) requestAnimationFrame(f); else ctx.clearRect(0, 0, innerWidth, innerHeight);
  })(s);
}

/* ---------- the centre panel, the opening steps and the preview headline ---------- */
function renderPanel() {
  const panel = $("panel");
  panel.className = "panel is-" + mode;
  const run = ["running", "moving", "undoing"].includes(mode);
  panel.replaceChildren(...(run ? [runCard()] : []));
  $("opening").classList.toggle("picked", !!pick.source);
  $("steps").replaceChildren(...(mode === "setup" ? [setupCard()] : []));
  $("previewHero").replaceChildren(...(mode === "preview" ? previewCard() : []));
  paintIcons(panel); paintIcons($("steps")); paintIcons($("previewHero"));
}

/* setup: choose folder -> counts -> sorted folder -> Start, beside the cloud of prints */
function setupCard() {
  const box = el("div", { class: "setup" });
  const pathBox = (key, placeholder) => {
    const input = el("input", { class: "field", placeholder, value: pick[key] || "", "aria-label": key === "source" ? "Folder to sort" : "Sorted folder" });
    const use = el("button", { class: "mx-btn solid", onclick: () => choose(key, input.value.trim()) }, "Use");
    input.onkeydown = e => { if (e.key === "Enter") use.click(); };
    setTimeout(() => input.focus(), 30);
    return el("div", { class: "typed" }, input, use);
  };
  const typeLink = key => el("button", { class: "linkish", onclick: () => { pick.typing = key; renderPanel(); } }, "or type a path");

  if (!pick.source) {
    if (pick.typing === "source") box.append(pathBox("source", "C:\\Users\\you\\Pictures\\Phone"));
    else box.append(el("div", { class: "acts" },
      el("button", { class: "mx-btn solid go", onclick: () => pickFolder("source") }, "Choose folder"), typeLink("source")));
    const last = S.settings && S.settings.source;
    if (last) box.append(el("button", { class: "linkish recent", title: last, onclick: () => choose("source", last) }, `Last time: ${tilde(last)}`));
    return box;
  }

  const pk = pick.peek;
  box.append(el("div", { class: "q done" }, el("div", {},
    el("h3", {}, "Folder"), el("div", { class: "picked", title: pick.source }, tilde(pick.source)),
    pk ? el("p", { class: "meta" }, `${plural(pk.photos, "photo")} · ${plural(pk.videos, "video")} · ${size(pk.bytes)}`) : el("p", { class: "meta" }, "Counting…")),
    el("button", { class: "linkish", onclick: () => { Object.assign(pick, { source: null, peek: null, library: null, typing: null }); renderPanel(); setHeader(); syncStage(); } }, "Change")));
  if (pk && pk.online_only) box.append(el("div", { class: "notice" }, icon("alert"), el("p", {},
    el("b", {}, `${plural(pk.online_only, "file or folder", "files or folders")} only in OneDrive online`), " will be left alone. To include them, right-click the folder, choose ",
    el("b", {}, "Always keep on this device"), ", then choose the folder again.")));
  if (pk && Object.keys(pk.skipped || {}).length) box.append(el("p", { class: "meta skipped" },
    "Skipped: " + Object.entries(pk.skipped).map(([r, n]) => `${plain(r)} (${fmt(n)})`).join(" · ")));

  if (!pick.library) {
    if (!pk) return box;
    const sug = pk.suggested_library || pick.source + " (sorted)";
    box.append(el("div", { class: "q" },
      el("h2", {}, "Where should the sorted folders go?"),
      el("p", {}, "Files are moved there by renaming, on the same drive. Nothing is copied or deleted, and you can undo the sort.")));
    if (pick.typing === "library") box.append(pathBox("library", sug), el("button", { class: "linkish recent", onclick: () => choose("library", sug) }, `Use ${tilde(sug)}`));
    else box.append(el("div", { class: "acts col" },
      el("p", { class: "meta mono", title: sug }, tilde(sug)),
      el("div", { class: "row" }, el("button", { class: "mx-btn solid", onclick: () => choose("library", sug) }, "Use this folder"),
        el("button", { class: "mx-btn", onclick: () => pickFolder("library") }, "Choose another folder"), typeLink("library"))));
    return box;
  }
  box.append(el("div", { class: "q done" }, el("div", {},
    el("h3", {}, "Sorted folder"), el("div", { class: "picked", title: pick.library }, tilde(pick.library))),
    el("button", { class: "linkish", onclick: () => { pick.library = null; pick.typing = null; renderPanel(); setHeader(); } }, "Change")));

  const files = pk ? pk.photos + pk.videos : 0;
  box.append(el("div", { class: "start" },
    el("label", { class: "check-row" }, el("input", { type: "checkbox", checked: pick.sample, onchange: e => { pick.sample = e.target.checked; renderPanel(); } }),
      el("span", {}, el("b", {}, `Try ${SAMPLE} files first`), el("small", {}, "A quick look at how well the folders fit, before a full sort."))),
    el("div", { class: "acts" }, el("button", { class: "mx-btn solid go", onclick: startSorting }, "Start"),
      el("p", { class: "meta" }, `Looks at ${plural(pick.sample ? Math.min(SAMPLE, files) : files, "file")} on this laptop. Nothing moves yet.`))));
  return box;
}

async function pickFolder(kind) {
  try {
    const r = await api("/api/pick", { kind });
    if (r.path) await choose(kind, r.path);
  } catch (e) {}
}
async function choose(key, path) {
  if (!path) return toast("Choose a folder first.");
  pick.typing = null;
  if (key === "source") {
    Object.assign(pick, { source: path, peek: null, library: null });
    renderPanel(); setHeader(); setPill("busy", "Looking at the folder");
    try { pick.peek = await api("/api/peek", { source: path }); pick.source = pick.peek.source; }
    catch (e) { pick.source = null; renderPanel(); setHeader(); setPill(null, "Choose a folder"); return; }
    setPill(null, "Choose a folder");
    if (!pick.peek.photos && !pick.peek.videos) { toast("There are no photos or videos in that folder."); pick.source = pick.peek = null; }
  } else pick.library = path;
  renderPanel(); setHeader();
  if (key === "source") syncStage();
}

async function startSorting() {
  if (!pick.source || !pick.library) return;
  try { S = await api("/api/sort", { source: pick.source, library: pick.library, limit: pick.sample ? SAMPLE : 0 }); }
  catch (e) { return; }
  plan = summary = null;
  beginRunning();
}

/* running, moving and undoing: poll the server */
let poller = 0, lastLabels = 0, libraryLoaded = false;
function startPolling(fn) { clearInterval(poller); poller = setInterval(fn, 900); fn(); }
function stopPolling() { clearInterval(poller); poller = 0; }

function beginRunning() {
  mode = "running"; libraryLoaded = false; finishing = false; lastLabels = 0;
  items = []; byId = {}; queue.length = 0; queued.clear();
  $("fly").replaceChildren(); flying = 0;
  clearSphere(); buildCards();
  setHeader(); renderPanel(); updateStats(); syncStage();
  startPolling(pollRun);
}
let polling = false;
async function pollRun() {
  if (polling) return;
  polling = true;
  try { await pollRunOnce(); } finally { polling = false; }
}
async function pollRunOnce() {
  try { S = await api("/api/state", undefined, true); } catch (e) { return; }
  const j = S.job;
  if (j.kind !== "sort") return;
  setPill(j.running ? "busy" : null, j.running ? PHASE_LONG[j.phase] || "Getting ready" : j.error ? "Stopped" : "Preview ready");
  if (!libraryLoaded && j.phase && (j.phase !== "scan" || !j.running) && !j.error) {
    libraryLoaded = true;
    await loadInventory();
    buildCards(); sphereFromItems(); setHeader();
  }
  if (libraryLoaded && j.running && ["label", "compare", "plan"].includes(j.phase) && performance.now() - lastLabels > 1100) {
    lastLabels = performance.now();
    const live = await api("/api/labels", undefined, true).catch(() => ({}));
    for (const [id, key] of Object.entries(live || {})) {
      const it = byId[id];
      if (it && !flown.has(it.id) && !queued.has(it.id)) { it.key = key; enqueue(it); }
    }
    kick();
  }
  renderPanel(); updateStats();
  if (j.running) return;
  stopPolling();
  if (j.error) { setPill(null, "Stopped"); clearSphere(); return; }
  // The preview: its cards are final (a photo labelled earlier may now be set aside as blurry or similar).
  usePlan(await api("/api/plan", undefined, true).catch(() => ({ plan: null })));
  for (const it of items) if (it.key && !flown.has(it.id) && !queued.has(it.id)) enqueue(it);
  finishing = true;
  kick();
  checkFinish();
}
function checkFinish() {
  if (finishing && mode === "running" && !queue.length && !flying) { finishing = false; enterPreview(); }
}
function runCard() {
  const j = S.job || {};
  if (mode === "moving" || mode === "undoing") {
    const word = mode === "moving" ? "Moving files" : "Putting files back";
    const pct = j.total ? Math.round(j.done / j.total * 100) : 0;
    return el("div", { class: "run" },
      el("div", { class: "run-h" }, el("b", {}, word), el("span", { class: "num" }, j.total ? `${fmt(j.done)} of ${fmt(j.total)}` : "Starting")),
      el("div", { class: "pbar" }, el("i", { style: `width:${pct}%` })),
      el("p", { class: "meta" }, mode === "moving" ? "Each file is renamed into its folder and written in the journal first, so it can be undone." : "Files go back to where they were. Anything that changed since is left alone and listed."));
  }
  const failed = !j.running && !!j.error;
  const cur = PHASES.indexOf(j.phase);
  const steps = PHASES.map((p, idx) => {
    const state = (!j.running && !failed) || idx < cur ? "ok" : idx === cur ? (failed ? "bad" : "now") : "";
    return el("li", { class: state }, state === "ok" ? icon("check") : el("i", {}), PHASE_SHORT[p]);
  });
  const pct = failed ? 100 : !j.running ? 100 : j.total ? Math.round(j.done / j.total * 100) : 0;
  return el("div", { class: "run" + (failed ? " failed" : "") },
    el("div", { class: "run-h" }, el("b", {}, failed ? "The sort stopped" : j.running ? PHASE_LONG[j.phase] || "Getting ready" : "Making the preview"),
      el("span", { class: "num" }, j.running && j.total ? `${fmt(j.done)} of ${fmt(j.total)}` : "")),
    el("div", { class: "pbar" }, el("i", { style: `width:${pct}%` })),
    el("ol", { class: "phases" }, steps),
    failed ? el("p", { class: "err" }, j.error, " Nothing was moved.") : null,
    failed ? el("button", { class: "mx-btn small solid", onclick: () => { mode = "setup"; buildCards(); setHeader(); renderPanel(); syncStage(); setPill(null, "Choose a folder"); } }, "Back to the folders") : null);
}

/* preview: what would happen, and the Move button */
function folderRows() {
  const order = [], meta = {};
  for (const it of items) {
    if (!it.pi) continue;
    const key = cardKey(it.pi);
    const name = key in REVIEW ? REVIEW[key] : it.pi.folder.split("\\")[0];
    if (!meta[name]) meta[name] = catBy[key] || { label: name };
  }
  const rank = c => c.kind === "review" ? 1000 + (c.key === "_blurry") : Math.max(0, cats.indexOf(c));
  for (const [name, months] of Object.entries((summary && summary.folders) || {})) {
    const total = Object.values(months).reduce((a, b) => a + b, 0);
    const list = Object.entries(months).sort(([a], [b]) => a === "Unknown date" ? 1 : b === "Unknown date" ? -1 : b.localeCompare(a));
    order.push({ name, c: meta[name] || { label: name }, total, list });
  }
  return order.sort((a, b) => rank(a.c) - rank(b.c));
}
function previewCard() {  // the headline over the stacks; the numbers behind it are in the drawer
  const n = plan ? plan.items.length : 0;
  const lib = plan ? plan.library : "";
  const planned = items.filter(it => it.pi), videos = planned.filter(it => it.kind === "video").length;
  const noun = videos === planned.length && n ? (n === 1 ? "video" : "videos") : videos ? (n === 1 ? "item" : "photos and videos") : n === 1 ? "photo" : "photos";
  const folders = shown.filter(c => c.landed && c.landed.length).length;
  return [
    el("div", { class: "r-words" },
      el("h2", {}, `${fmt(n)} ${noun},`, el("br"), `${plural(folders, "folder")}.`),
      el("p", {}, el("b", {}, "Nothing has moved yet."), stage ? " Hover a stack to look inside it, click it to open it." : " Open a folder to look inside it.", " They would go into ",
        el("span", { class: "path", title: lib }, tilde(lib)), ".")),
    el("div", { class: "r-acts" },
      el("button", { class: "mx-btn solid go", onclick: confirmMove, disabled: !n }, "Move files"),
      el("button", { class: "mx-btn go", onclick: openDetails }, "Details"),
      el("button", { class: "mx-btn ghost", onclick: newSort }, "Start over"))];
}
/* the per-month totals, the copies and the files that stay, in a drawer at the side */
function openDetails() {
  const sm = summary || { exact: 0, similar: 0, blurry: 0, unsure: 0, left: 0 };
  const rows = folderRows();
  const left = plan ? plan.left : [];
  const byReason = {};
  for (const e of left) (byReason[e.reason] = byReason[e.reason] || []).push(e.path);
  overlay(el("div", { class: "fb-scrim drawer-scrim", onclick: e => e.target === e.currentTarget && closeAll() },
    el("div", { class: "fb-dialog drawer", role: "dialog", "aria-modal": "true", "aria-label": "Details" },
      el("div", { class: "fb-head" }, el("h2", {}, "Details"), el("button", { class: "mx-icon", onclick: closeAll, "aria-label": "Close" }, icon("x"))),
      el("div", { class: "fb-rows" },
        el("div", { class: "pv-strip" },
          stat("Exact", sm.exact, "Exact copies, set aside in _Review\\duplicates"), stat("Similar", sm.similar, "Similar shots, set aside in _Review\\duplicates"),
          stat("Blurry", sm.blurry, "Strongly blurred photos, set aside in _Review\\blurry"), stat("Unsure", sm.unsure, "Best guesses, marked Unsure in their folders")),
        sm.unsure ? el("p", { class: "meta" }, `${plural(sm.unsure, "photo or video", "photos and videos")} are a best guess, marked Unsure in their folders. Open a folder to check them.`) : null,
        el("h3", {}, "By folder and month"),
        rows.length ? el("ul", { class: "pv-folders" }, rows.map(r => el("li", {},
          el("div", { class: "pv-f" }, el("span", { class: "name" }, r.c.kind === "review" ? `${r.c.label} (${r.name})` : r.name), el("b", { class: "num" }, fmt(r.total))),
          el("div", { class: "pv-m" }, r.list.map(([m, k]) => el("span", {}, m, " ", el("em", {}, fmt(k)))))))) : el("p", { class: "mx-empty" }, "No files would move."),
        left.length ? el("details", { class: "pv-left" },
          el("summary", {}, `${plural(left.length, "file stays", "files stay")} where ${left.length === 1 ? "it is" : "they are"}`),
          Object.entries(byReason).map(([r, paths]) => el("div", { class: "pv-reason" },
            el("b", {}, `${plain(r)} (${fmt(paths.length)})`),
            el("ul", {}, paths.slice(0, 50).map(p => el("li", { title: p }, tilde(p))), paths.length > 50 ? el("li", { class: "more" }, `and ${fmt(paths.length - 50)} more`) : null)))) : null))));
}
const stat = (label, v, title) => el("div", { title },el("small", {}, label), el("b", { class: "num" }, fmt(v || 0)));

function enterPreview() {
  mode = "preview";
  fillStatic();
  setPill("live", "Preview ready");
  setHeader(); renderPanel(); updateStats();
  syncStage(true);
}

/* move */
function confirmMove() {
  const n = plan ? plan.items.length : 0;
  dialog("Move files", el("p", {}, `${plural(n, "item")} will be moved into ${tilde(plan.library)}, by renaming on the same drive. An item is a photo or video with the files that go with it. Nothing is copied or deleted, and you can undo this sort afterwards.`),
    "Move files", startMove);
}
async function startMove() {
  try { S = await api("/api/move", {}); } catch (e) { return; }
  beginJob("moving");
}
function beginJob(kind) {
  mode = kind;
  setPill("busy", kind === "moving" ? "Moving files" : "Putting files back");
  setHeader(); renderPanel(); updateStats(); syncStage();
  startPolling(pollJob);
}
async function pollJob() {
  if (polling) return;
  polling = true;
  try {
    try { S = await api("/api/state", undefined, true); } catch (e) { return; }
    const j = S.job;
    renderPanel(); updateStats();
    if (j.running) return;
    stopPolling();
    if (mode === "moving") afterMove(j); else afterUndo(j);
  } finally { polling = false; }
}
function afterMove(j) {
  const r = S.report && S.report.kind === "move" && plan && S.report.run === plan.run ? S.report : null;
  const run = r && (S.runs || []).find(x => x.run === r.run);
  if (!run) {  // no report, as after a restart: show what the server now holds, read from the journal
    if (j.error) toast(j.error);
    return route();
  }
  doneInfo = doneFrom(run);
  showDone(true);
  if (j.error) toast(j.error);
}
async function afterUndo(j) {
  const r = S.report && S.report.kind === "undo" ? S.report : null;
  if (j.error) toast(j.error);
  await route();
  if (r) undoResult(r);
}

/* done: the check, the counts and what comes next */
const doneFrom = run => ({ moved: run.items || 0, stayed: run.stayed || [], run: run.run, interrupted: run.state === "interrupted" });
function showDone(celebrate) {
  mode = "done";
  const lib = plan ? plan.library : "";
  const folders = cats.filter(c => c.landed && c.landed.length).length;
  const noun = doneInfo.moved === 1 && !doneInfo.interrupted ? "item" : "items";
  $("bigWord").textContent = doneInfo.interrupted ? `${noun} confirmed moved` : `${noun} moved`;
  $("bigF").replaceChildren("into ", el("b", {}, plural(folders, "folder")), " in ", el("span", { class: "path", title: lib }, tilde(lib)));
  const chips = [];
  const aside = stats.dupes + stats.blurry;
  if (aside) chips.push(el("span", { class: "chip" }, `${fmt(aside)} set aside in _Review (${size(stats.aside)})`));
  if (doneInfo.interrupted) chips.push(el("button", { class: "chip warn", onclick: openHistory }, "The move was interrupted, so some files may be unclear: see History"));
  const stayed = doneInfo.stayed || [];
  if (stayed.length) chips.push(el("button", { class: "chip warn", onclick: () => listDialog("Stayed where they were", stayed.map(s => [s.path, plain(s.reason)])) },
    `${plural(stayed.length, "file")} stayed where ${stayed.length === 1 ? "it was" : "they were"}`));
  $("chips").replaceChildren(...chips);
  $("doneActs").replaceChildren(
    el("button", { class: "mx-btn", onclick: () => confirmUndo(runById(doneInfo.run)) }, icon("undo"), "Undo this sort"),
    el("button", { class: "mx-btn", onclick: openSorted }, icon("folder"), "Open sorted folder"),
    el("button", { class: "mx-btn solid", onclick: newSort }, icon("plus"), "New sort"));
  paintIcons($("doneHero"));
  setPill("live", "Moved");
  setHeader(); renderPanel(); updateStats(); syncStage(true);
  if (celebrate) { countUp($("bigN"), doneInfo.moved, 900); confetti(); }
  else $("bigN").textContent = fmt(doneInfo.moved);
}
const openSorted = () => api("/api/open", { folder: "" }).catch(() => {});
const runById = id => (S.runs || []).find(r => r.run === id);

/* undo */
function newestUndoable() { return (S.runs || []).find(r => r.state !== "undone") || null; }
function confirmUndo(run) {
  if (!run) return;
  const newest = newestUndoable();
  if (!newest || newest.run !== run.run) return toast("Undo the newer sorts first, newest first.");
  dialog("Undo this sort", el("p", {}, `The ${plural(run.moved || 0, "file")} this sort moved go back to where they were. A file that was changed or moved since stays where it is and is listed.`),
    "Undo sort", async () => {
      try { S = await api("/api/undo", { run: run.run }); } catch (e) { return; }
      closeAll();
      beginJob("undoing");
    });
}
function undoResult(r) {
  const waiting = (r.pending || []).length;
  const rows = [...(r.pending || []).map(p => [p.path, `still at ${tilde(p.now)}: ${plain(p.reason)}`]),
    ...(r.gone || []).map(g => [g.path, `no longer at ${tilde(g.was)}`]),
    ...(r.split || []).map(s => [s.path, `now at ${tilde(s.now)}: ${plain(s.reason)}`])];
  if (!rows.length) return toast(`Put back ${plural(r.restored, "file")}.`);
  listDialog(`Put back ${plural(r.restored, "file")}` + (waiting ? `; ${fmt(waiting)} waiting` : ""), rows,
    waiting ? "Files that are waiting were not put back. Undo can be run again from History once the reason is fixed."
      : "These were not where the sort had left them, so nothing was done to them.");
}

/* history */
const STATE_WORDS = { moved: "Moved", interrupted: "Interrupted", "partly undone": "Partly undone", undone: "Undone" };
async function openHistory() {
  try { S = await api("/api/state", undefined, true); } catch (e) {}
  setHeader();
  const runs = S.runs || [], newest = newestUndoable();
  const busy = S.job && S.job.running;
  const when = w => { const d = new Date(String(w).slice(0, 23)); return isNaN(d) ? w : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }); };
  const rows = runs.map(r => el("div", { class: "h-run" },
    el("div", { class: "h-top" },
      el("b", {}, when(r.when)), el("span", { class: "h-state s-" + r.state.replace(" ", "-") }, STATE_WORDS[r.state] || r.state),
      el("span", { class: "spacer" }),
      r.state === "undone" ? null : el("button", { class: "mx-btn small", disabled: busy || !newest || newest.run !== r.run,
        title: newest && newest.run !== r.run ? "Undo the newer sorts first, newest first." : busy ? "Wait until the current job finishes." : "",
        onclick: () => confirmUndo(r) }, icon("undo"), "Undo")),
    el("p", { class: "meta", title: `${r.source} → ${r.library}` }, `${plural(r.moved, "file")} moved · ${tilde(r.source)} → ${tilde(r.library)}`),
    r.pending && r.pending.length ? el("div", { class: "h-pending" }, el("b", {}, `${plural(r.pending.length, "file")} still waiting`),
      el("ul", {}, r.pending.slice(0, 50).map(p => el("li", { title: p.path }, tilde(p.path), el("small", {}, ` now at ${tilde(p.now)}: ${plain(p.reason)}`))))) : null,
    r.stayed && r.stayed.length ? el("details", {}, el("summary", {}, `${plural(r.stayed.length, "file")} stayed where ${r.stayed.length === 1 ? "it was" : "they were"}`),
      el("ul", {}, r.stayed.slice(0, 100).map(s => el("li", { title: s.path }, tilde(s.path), el("small", {}, ` ${plain(s.reason)}`))))) : null));
  overlay(el("div", { class: "fb-scrim", onclick: e => e.target === e.currentTarget && closeAll() },
    el("div", { class: "fb-dialog", role: "dialog", "aria-modal": "true", "aria-label": "History" },
      el("div", { class: "fb-head" }, el("h2", {}, "History"), el("button", { class: "mx-icon", onclick: closeAll, "aria-label": "Close" }, icon("x"))),
      el("div", { class: "fb-rows" }, rows.length ? rows : el("p", { class: "mx-empty" }, "No sorts have been moved yet."),
        el("p", { class: "note" }, "Only the newest sort that is not undone can be undone. Undo the newer sorts first, newest first.")))));
}

/* ---------- dialogs ---------- */
function closeAll() { $("overlay").replaceChildren(); document.removeEventListener("keydown", lbKeys); }
function overlay(...nodes) {
  closeAll(); $("overlay").append(...nodes); paintIcons($("overlay"));
  const f = $("overlay").querySelector("[autofocus], .fb-dialog button, .lightbox button"); if (f) f.focus();
}
addEventListener("keydown", e => { if (e.key === "Escape" && !document.querySelector(".lightbox")) closeAll(); });
function dialog(title, body, okText, onOk) {
  let busy = false;
  overlay(el("div", { class: "fb-scrim", onclick: e => e.target === e.currentTarget && closeAll() },
    el("div", { class: "fb-dialog small", role: "dialog", "aria-modal": "true", "aria-label": title },
      el("div", { class: "fb-head" }, el("h2", {}, title), el("button", { class: "mx-icon", onclick: closeAll, "aria-label": "Close" }, icon("x"))),
      el("div", { class: "fb-rows" }, body),
      el("div", { class: "fb-foot" }, el("span", { class: "spacer" }),
        el("button", { class: "mx-btn ghost", onclick: closeAll }, "Cancel"),
        el("button", { class: "mx-btn solid", autofocus: true, onclick: async () => { if (busy) return; busy = true; closeAll(); await onOk(); } }, okText)))));
}
function listDialog(title, rows, note) {
  overlay(el("div", { class: "fb-scrim", onclick: e => e.target === e.currentTarget && closeAll() },
    el("div", { class: "fb-dialog", role: "dialog", "aria-modal": "true", "aria-label": title },
      el("div", { class: "fb-head" }, el("h2", {}, title), el("button", { class: "mx-icon", onclick: closeAll, "aria-label": "Close" }, icon("x"))),
      el("div", { class: "fb-rows" }, note ? el("p", { class: "note" }, note) : null,
        el("ul", { class: "plain-list" }, rows.slice(0, 300).map(([p, why]) => el("li", { title: p }, el("span", {}, tilde(p)), el("small", {}, why)))),
        rows.length > 300 ? el("p", { class: "note" }, `and ${fmt(rows.length - 300)} more`) : null))));
}

function openFolders() {
  const draft = cats.map(c => ({ ...c }));
  const list = el("div", { class: "folder-list" });
  const slug = s => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 24) || "folder";
  function row(c) {
    const seg = el("div", { class: "mx-seg" }, ["photo", "video"].map(k => el("button", { "aria-pressed": c.kind === k, onclick: () => { c.kind = k; render(); } }, k === "photo" ? "Photos" : "Videos")));
    return el("div", { class: "folder-row" },
      el("input", { value: c.label, placeholder: "Folder name", "aria-label": "Folder name", maxlength: 60, oninput: e => c.label = e.target.value }),
      el("input", { class: "rule", value: c.rule || "", placeholder: "What goes in here, in plain words", "aria-label": "What goes in it", maxlength: 400, oninput: e => c.rule = e.target.value }),
      seg,
      el("button", { class: "mx-icon", "aria-label": `Delete ${c.label || "folder"}`, onclick: () => { draft.splice(draft.indexOf(c), 1); render(); } }, icon("trash")));
  }
  function render() {
    list.replaceChildren(el("h4", {}, "Photo folders"), ...draft.filter(c => c.kind === "photo").map(row),
      el("h4", {}, "Video folders"), ...draft.filter(c => c.kind === "video").map(row));
    paintIcons(list);
  }
  const add = kind => () => { draft.push({ key: "", kind, label: "", emoji: "", rule: "" }); render(); };
  async function saveIt() {
    for (const c of draft) {
      if (!c.label.trim()) return toast("Every folder needs a name.");
      c.label = c.label.trim(); c.rule = (c.rule || "").trim() || c.label;
      if (!c.key) { let k = slug(c.label), i = 2; while (draft.some(d => d !== c && d.key === k)) k = slug(c.label) + "-" + i++; c.key = k; }
    }
    try { S = await api("/api/categories", { categories: draft.map(({ key, kind, label, emoji, rule }) => ({ key, kind, label, emoji, rule })) }); }
    catch (e) { return; }
    closeAll();
    setCats(S.categories);
    if (mode === "setup") buildCards();
    toast(mode === "done" ? "Saved. The next sort uses the new folders." : "Saved.");
    watchEmbed();
  }
  render();
  overlay(el("div", { class: "fb-scrim", onclick: e => e.target === e.currentTarget && closeAll() },
    el("div", { class: "fb-dialog", role: "dialog", "aria-modal": "true", "aria-label": "Edit folders" },
      el("div", { class: "fb-head" }, el("h2", {}, "Folders"), el("button", { class: "mx-icon", onclick: closeAll, "aria-label": "Close" }, icon("x"))),
      el("div", { class: "fb-rows" }, list,
        el("p", { class: "note" }, "Describe each folder the way you would explain it to a friend; the model on this laptop compares every photo with these words. The last folder of each kind catches everything that fits nowhere else.")),
      el("div", { class: "fb-foot" },
        el("button", { class: "mx-btn", onclick: add("photo") }, icon("plus"), "Photo folder"),
        el("button", { class: "mx-btn", onclick: add("video") }, icon("plus"), "Video folder"),
        el("span", { class: "spacer" }),
        el("button", { class: "mx-btn ghost", onclick: closeAll }, "Cancel"),
        el("button", { class: "mx-btn solid", onclick: saveIt }, "Save folders")))));
}
/* Saving folders starts a short job that gets them ready; a sort cannot start until it ends. */
let embedT = 0;
function watchEmbed() {
  clearInterval(embedT);
  const pill = $("pilltext").textContent;
  setPill("busy", "Getting the folders ready"); setHeader();
  embedT = setInterval(async () => {
    try { S = await api("/api/state", undefined, true); } catch (e) { return; }
    if (S.job.running && S.job.kind === "embed") return;
    clearInterval(embedT);
    setPill(mode === "done" ? "live" : null, pill); setHeader();
    if (S.job.error) toast(S.job.error); else toast("The folders are ready.");
  }, 900);
}

/* ---------- browsing a folder card ---------- */
const REASON_WORDS = { exact: "Exact copy", similar: "Similar shot", blurry: "Looks blurry", "moved by you": "Moved by you" };
function openFolder(c, unsureOnly) {
  if (mode === "setup" || mode === "loading") return;
  const all = c.landed;
  const unsure = it => it.pi && it.pi.unsure && it.pi.reason === "category";
  const anyUnsure = all.some(unsure);
  const list = unsureOnly ? all.filter(unsure) : all;
  const isDupes = c.key === "_duplicates";
  const grid = el("div", { class: "browse" + (isDupes ? " pairs" : "") });
  let count = 0;
  const thumb = (it, i, extra) => el("button", { class: "tile", onclick: () => lightbox(list, i, c), "aria-label": it.name },
    el("img", { src: it.src, alt: "", loading: "lazy" }),
    it.kind === "video" ? el("span", { class: "vid" }, icon("play"), it.duration ? Math.round(it.duration) + "s" : "video") : null,
    unsure(it) ? el("span", { class: "unsure" }, "Unsure") : null, extra || null);
  const keptOf = it => {
    const pi = it.pi || {};
    const k = pi.kept_id != null ? byId[pi.kept_id] : null;
    if (k) return el("button", { class: "tile kept", onclick: () => lightbox([k], 0, null), "aria-label": `Kept copy: ${k.name}` }, el("img", { src: k.src, alt: "", loading: "lazy" }), el("span", { class: "tag" }, "Kept"));
    return el("div", { class: "tile kept none", title: pi.kept || "" }, el("span", {}, pi.kept ? "Kept copy is already in the sorted folder" : "Set aside by you"), pi.kept ? el("small", {}, base(pi.kept)) : null);
  };
  const more = () => {
    grid.querySelector(".more")?.remove();
    const from = count;
    list.slice(from, from + 120).forEach((it, k) => {
      if (isDupes) grid.append(el("div", { class: "pair" }, thumb(it, from + k), keptOf(it),
        el("small", {}, (REASON_WORDS[it.pi && it.pi.reason] || "Set aside") + (it.pi && it.pi.kept ? ` of ${base(it.pi.kept)}` : ""))));
      else grid.append(thumb(it, from + k));
    });
    count += 120;
    if (count < list.length) grid.append(el("button", { class: "mx-btn more", onclick: more }, `Show ${fmt(Math.min(120, list.length - count))} more`));
  };
  more();
  const folderRel = c.key in REVIEW ? REVIEW[c.key] : (all.find(it => it.pi) || {}).pi?.folder.split("\\")[0];
  const again = !!$("overlay").querySelector(".fb-scrim");  // redrawn in place: no second entrance
  overlay(el("div", { class: "fb-scrim" + (again ? " still" : ""), onclick: e => e.target === e.currentTarget && closeAll() },
    el("div", { class: "fb-dialog wide", role: "dialog", "aria-modal": "true", "aria-label": c.label },
      el("div", { class: "fb-head" }, el("h2", {}, c.label, el("span", { class: "mx-count" }, fmt(list.length))),
        el("div", { class: "acts" },
          anyUnsure ? el("button", { class: "mx-btn small", "aria-pressed": !!unsureOnly, onclick: () => openFolder(c, !unsureOnly) }, unsureOnly ? icon("check") : null, "Unsure only") : null,
          mode === "done" && folderRel ? el("button", { class: "mx-btn small", onclick: () => api("/api/open", { folder: folderRel }).catch(() => {}) }, icon("folder"), "Open in Explorer") : null,
          el("button", { class: "mx-icon", onclick: closeAll, "aria-label": "Close" }, icon("x")))),
      c.note ? el("p", { class: "fb-note" }, c.note[0].toUpperCase() + c.note.slice(1) + (isDupes ? ", each beside the copy that is kept." : ".")) : null,
      list.length ? grid : el("p", { class: "mx-empty", style: "padding:22px" }, "Nothing in this folder."))));
}

let lbKeys = () => {};
function lightbox(list, i, fromCard) {
  const it = list[i], pi = it.pi || {};
  const full = withKey(`/api/file/${it.id}`);
  const media = it.kind === "video" ? el("video", { src: full, controls: true, autoplay: true, playsinline: true, poster: it.src }) : el("img", { src: full, alt: it.name });
  media.addEventListener("error", () => toast("This file could not be shown here. It may be only in OneDrive online, or open in another program."));
  const notes = [size(bytesOf(it)), pi.month, `${i + 1} of ${fmt(list.length)}`].filter(Boolean);
  const why = pi.reason && pi.reason !== "category" ? REASON_WORDS[pi.reason] + (pi.kept && pi.reason !== "moved by you" ? ` of ${base(pi.kept)}` : "") : pi.unsure ? "Best guess (unsure)" : "";
  let move = null;
  if (mode === "preview" && it.pi) {
    const opts = cats.filter(c => c.kind === it.kind).map(c => el("option", { value: c.key, selected: c.key === it.key }, c.label));
    opts.push(el("option", { value: "_duplicates", selected: it.key === "_duplicates" }, "Set aside: Duplicates"));
    if (it.kind !== "video") opts.push(el("option", { value: "_blurry", selected: it.key === "_blurry" }, "Set aside: Blurry"));
    move = el("select", { class: "mx-select", "aria-label": "Move to", onchange: e => reassign(it, e.target.value, e.target, fromCard) }, opts);
  }
  const close = () => { box.remove(); document.removeEventListener("keydown", lbKeys); };
  const box = el("div", { class: "lightbox", role: "dialog", "aria-modal": "true", "aria-label": it.name },
    el("div", { class: "media" }, media),
    el("div", { class: "bar" },
      el("b", {}, it.name), el("small", {}, notes.join(" · ")),
      why ? el("span", { class: "why" }, why) : null,
      pi.lookalike ? el("small", { title: String(pi.lookalike) }, `Looks like ${base(String(pi.lookalike))} in the sorted folder`) : null,
      el("span", { class: "spacer" }),
      move ? el("small", {}, "Move to") : null, move,
      el("button", { class: "mx-btn small", onclick: () => api("/api/open", { id: it.id }).catch(() => {}) }, icon("reveal"), "Open in Explorer")),
    el("button", { class: "nav prev", "aria-label": "Previous", onclick: () => i > 0 && lightbox(list, i - 1, fromCard) }, icon("left")),
    el("button", { class: "nav next", "aria-label": "Next", onclick: () => i < list.length - 1 && lightbox(list, i + 1, fromCard) }, icon("right")),
    el("button", { class: "mx-icon close", "aria-label": "Close", onclick: close }, icon("x")));
  document.querySelector(".lightbox")?.remove();
  document.removeEventListener("keydown", lbKeys);
  lbKeys = e => {
    if (e.target.matches && e.target.matches("select")) return;
    if (e.key === "ArrowLeft" && i > 0) lightbox(list, i - 1, fromCard);
    if (e.key === "ArrowRight" && i < list.length - 1) lightbox(list, i + 1, fromCard);
    if (e.key === "Escape") { e.stopPropagation(); close(); }
  };
  document.addEventListener("keydown", lbKeys);
  $("overlay").append(box);
  paintIcons(box);
  box.querySelector(".close").focus();
}
async function reassign(it, target, select, fromCard) {
  let r;
  try { r = await api("/api/reassign", { id: it.id, target }); }
  catch (e) { select.value = it.key; return; }  // the server said why, in the toast
  const at = plan.items.findIndex(x => x.id === it.id);
  if (at >= 0) plan.items[at] = r.item;
  it.pi = r.item; it.key = cardKey(r.item);
  summary = r.summary;
  fillStatic(); renderPanel(); setHeader(); syncStage();
  toast(`Now going to ${catBy[it.key] ? catBy[it.key].label : "that folder"}. Nothing moves until you press Move files.`);
  const card = fromCard && shown.find(c => c.key === fromCard.key);
  if (card) openFolder(card); else closeAll();
}

function shuffle(a) { for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; }

/* ---------- start, and finding out where we are ---------- */
function newSort() {
  mode = "setup";
  stopPolling();
  plan = summary = doneInfo = null; items = []; byId = {};
  Object.assign(pick, { source: null, library: null, peek: null, typing: null, sample: false });
  clearSphere(); $("fly").replaceChildren(); flying = 0; queue.length = 0; queued.clear();
  buildCards(); setHeader(); renderPanel(); updateStats(); syncStage();
  setPill(null, "Choose a folder");
}
async function route() {
  try { S = await api("/api/state"); } catch (e) { S = { categories: [], runs: [], job: {} }; }
  setCats(S.categories);
  const j = S.job || {};
  if (j.running && j.kind === "sort") { buildCards(); return beginRunning(); }
  let P = { plan: null };
  try { P = await api("/api/plan", undefined, true); } catch (e) {}
  const run = P.plan ? (S.runs || []).find(r => r.run === P.plan.run) : null;
  if (P.plan && (!P.moved || (run && run.state !== "undone"))) {
    await loadInventory();
    usePlan(P);
    if (j.running && (j.kind === "move" || j.kind === "undo")) { fillStatic(); return beginJob(j.kind === "move" ? "moving" : "undoing"); }
    if (!P.moved) return enterPreview();
    fillStatic();
    doneInfo = doneFrom(run);
    return showDone(false);
  }
  newSort();
  if (j.running && j.kind === "undo") return beginJob("undoing");
  if (j.running && j.kind === "embed") watchEmbed();
}
/* ---------- quit: the app has no window of its own ---------- */
function confirmQuit() {
  dialog("Quit photo sorter", "The app will close. Your files stay where they are, and you can still undo next time.", "Quit", async () => {
    try { await api("/api/quit", {}); } catch (e) { return; }
    clearInterval(poller); clearInterval(embedT);
    clearSphere(); $("fly").replaceChildren(); flat();
    document.body.replaceChildren(el("p", { class: "gone" }, "The photo sorter has closed. You can close this tab. To open it again, double-click start.bat."));
  });
}
async function init() {
  paintIcons();
  await route();
  const rep = S.report;
  if (rep && rep.kind === "recover") toast(rep.error || "A move or undo that stopped part-way was settled when the app started. History shows what happened.");
}
$("btnQuit").onclick = confirmQuit;
$("btnHistory").onclick = openHistory;
$("btnFolders").onclick = openFolders;
init();
