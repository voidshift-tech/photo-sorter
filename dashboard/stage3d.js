/* The 3D view behind the setup, preview and done screens. Its own module; app.js loads it with import().

   createStage({ canvas, layer, onOpen, still, onLost }) -> stage, or throws when WebGL cannot start.
     stage.cloud(urls)            the opening screen: a loose cloud of prints. urls: the folder's peek
                                  previews, or null (or none) for drawn sample prints.
     stage.stacks(groups, {fly})  the preview and done screens: one stack per group
                                  ({ key, label, note, urls }). fly: the prints fly in from the cloud first.
     stage.hide()                 nothing shown and no frames drawn (the sorting animation runs then).
     stage.dispose()              let everything go.
     stage.frames                 how many frames have been drawn, for checking that it rests.
   Each stack's hover area is a real button in `layer`, at a fixed place: the moving prints are never
   hit-tested. A click calls onOpen(key). still() says whether motion should be reduced.
   Frames are drawn only while something moves and the tab is shown. */
import * as THREE from "./vendor/three.module.js";

const INK = "#06070b", NAVY = "#0e121e";
const CLOUD_PRINTS = 150;
const MAX_STACK_PRINTS = 240;      // all stacks together, to spare the graphics chip
const FLY_SECONDS = 2.1;

/* ---------- prints ---------- */
let seed = 7;
const rnd = (a = 1, b) => { seed = (seed * 16807) % 2147483647; const r = seed / 2147483647; return b === undefined ? r * a : a + r * (b - a); };

function blankPrint() {
  const c = document.createElement("canvas"); c.width = 256; c.height = 320;
  const g = c.getContext("2d");
  g.fillStyle = "#efe6d3"; g.beginPath(); g.roundRect(0, 0, 256, 320, 14); g.fill();
  g.fillStyle = "#2a2e3a"; g.beginPath(); g.roundRect(14, 14, 228, 258, 6); g.fill();
  return { c, g };
}
/* A drawn sample picture, for before a folder is chosen. */
function drawnPrint(kind, variant) {
  const { c, g } = blankPrint();
  const rect = (x, y, w, h, f, r = 0) => { g.fillStyle = f; g.beginPath(); g.roundRect(x, y, w, h, r); g.fill(); };
  const disc = (x, y, r, f) => { g.fillStyle = f; g.beginPath(); g.arc(x, y, r, 0, 7); g.fill(); };
  const poly = (f, ...p) => { g.fillStyle = f; g.beginPath(); p.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.fill(); };
  const sky = (a, b) => { const s = g.createLinearGradient(0, 0, 0, 280); s.addColorStop(0, a); s.addColorStop(1, b); return s; };
  const pick = list => list[(variant + Math.floor(rnd(list.length))) % list.length];
  g.save(); g.beginPath(); g.roundRect(14, 14, 228, 258, 6); g.clip();
  const person = (x, y, s) => { disc(x, y, 38 * s, pick(["#f0c19c", "#c98f66", "#8d5a3c"])); disc(x, y - 22 * s, 34 * s, "#2b1c14"); disc(x, y + 6 * s, 31 * s, pick(["#f0c19c", "#d9a079", "#a56d4a"])); disc(x, y + 112 * s, 66 * s, pick(["#9c5f4b", "#27406e", "#2f5a4c", "#b8924a"])); };
  if (kind === 0) { rect(0, 0, 256, 290, pick(["#c9a193", "#8fa6bd", "#d2bb8c"])); person(128, 140, 1.5); }
  else if (kind === 1) { rect(0, 0, 256, 290, pick(["#9fb3a8", "#a7a2bd", "#d6bfa6"])); person(78, 165, 1); person(182, 150, 1.1); }
  else if (kind === 2) { rect(0, 0, 256, 290, pick(["#6f8f7c", "#b89a66", "#7f90b5"])); const f = pick(["#8a5a33", "#2f2a28", "#e9d3b0"]); poly(f, [60, 150], [70, 55], [120, 110]); poly(f, [196, 150], [186, 55], [136, 110]); disc(128, 175, 80, f); disc(98, 160, 11, "#111"); disc(158, 160, 11, "#111"); disc(128, 195, 15, "#111"); }
  else if (kind === 3) { rect(0, 0, 256, 290, pick(["#6e2f2c", "#1d3f36", "#8c6a35"])); disc(128, 145, 98, "#efe6d3"); disc(128, 145, 76, "#efe6d4"); for (let i = 0; i < 14; i++) disc(rnd(80, 176), rnd(100, 190), rnd(12, 28), pick(["#e2542f", "#4f9b46", "#f4bf3a", "#8c3b2a"])); }
  else if (kind === 4) { rect(0, 0, 256, 290, sky(pick(["#3f5f8c", "#a8705a", "#4b4672"]), "#d9c4a0")); disc(rnd(50, 210), rnd(55, 100), 28, "#fff6d8"); ["#5b7aa8", "#33557f", "#173253"].forEach((f, i) => { const x = rnd(-80, 90); poly(f, [x - 20, 290], [x + rnd(80, 130), 110 + i * 40], [x + 280, 290]); }); }
  else if (kind === 5) { rect(0, 0, 256, 290, sky("#0b1030", "#2b2558")); for (let x = 8; x < 250; x += 52) { const h = rnd(90, 210); rect(x, 290 - h, 44, h, "#151a42"); for (let y = 300 - h; y < 270; y += 18) for (let wx = x + 7; wx < x + 36; wx += 13) if (rnd() < .5) rect(wx, y, 6, 8, pick(["#d9b66e", "#a8705a", "#9db4c6"])); } }
  else if (kind === 6) { rect(0, 0, 256, 290, pick(["#e8d3bd", "#cfe0e8", "#e9d0d6"])); rect(0, 205, 256, 90, "#9a6b4b"); rect(34, 46, 110, 90, pick(["#27406e", "#2f5a4c", "#9c5f4b"]), 6); rect(130, 150, 96, 60, "#2b2f45", 12); disc(70, 195, 26, "#b8924a"); }
  else if (kind === 7) { rect(0, 0, 256, 290, "#6d7487"); rect(42, 28, 172, 240, "#fff", 4); rect(60, 52, rnd(70, 120), 13, "#1d2233", 3); for (let y = 86; y < 250; y += 18) rect(60, y, rnd(70, 136), 6, "#b8bdcb", 3); }
  else if (kind === 8) { rect(0, 0, 256, 290, pick(["#c8ad6a", "#8e5a72", "#5f8f80"])); g.fillStyle = "#111"; g.font = "700 40px Segoe UI, sans-serif"; g.textAlign = "center"; g.fillText(pick(["MONDAY", "NOPE.", "SAME", "WAIT"]), 128, 70); disc(128, 175, 66, "#fff"); disc(104, 160, 11, "#111"); disc(152, 160, 11, "#111"); rect(100, 195, 56, 10, "#111", 5); }
  else { rect(0, 0, 256, 290, "#10131f"); for (let y = 34; y < 255; y += 42) { const me = rnd() < .5; rect(me ? 92 : 30, y, rnd(90, 134), 30, me ? "#37518a" : "#2b3047", 15); } }
  g.restore();
  return c;
}
function shadowTexture() {
  const c = document.createElement("canvas"); c.width = c.height = 128;
  const g = c.getContext("2d"); g.filter = "blur(13px)"; g.fillStyle = "rgba(0,0,0,.6)";
  g.beginPath(); g.roundRect(28, 24, 72, 80, 10); g.fill();
  return new THREE.CanvasTexture(c);
}

export function createStage({ canvas, layer, onOpen = () => {}, still = () => false, onLost = () => {} }) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: "low-power" });
  if (!renderer.getContext()) throw new Error("no WebGL");
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 1.5));
  const scene = new THREE.Scene();
  const night = new THREE.Color(INK), navy = new THREE.Color(NAVY);
  scene.background = night.clone();
  scene.fog = new THREE.Fog(night.clone(), 17, 34);
  const camera = new THREE.PerspectiveCamera(36, 1, .1, 100);
  camera.position.set(0, 0, 18);

  const geo = new THREE.PlaneGeometry(1.2, 1.5, 10, 1);
  const p = geo.attributes.position;                       // a slight curl, like a real print
  for (let i = 0; i < p.count; i++) p.setZ(i, Math.pow(p.getX(i) / .6, 2) * .07);
  const shadeTex = shadowTexture();
  const shade = new THREE.MeshBasicMaterial({ map: shadeTex, transparent: true, depthWrite: false });
  const shadeGeo = new THREE.PlaneGeometry(2.1, 2.4);

  /* textures, by what they show; each with its own material. Dropped when no print uses them. */
  const looks = new Map();
  function look(id, make) {
    let found = looks.get(id);
    if (!found) {
      const tex = new THREE.CanvasTexture(make(found = { gone: false }));
      tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = 4;
      found.tex = tex;
      found.mat = new THREE.MeshBasicMaterial({ color: 0xe9e4da, map: tex, side: THREE.DoubleSide, transparent: true, alphaTest: .5 });
      looks.set(id, found);
    }
    return found;
  }
  const drawn = (kind, variant) => look(`drawn:${kind}:${variant}`, () => drawnPrint(kind, variant));
  const photo = url => look("url:" + url, entry => {
    const { c, g } = blankPrint();
    const img = new Image();
    img.decoding = "async";
    img.onload = () => {
      if (entry.gone) return;                              // replaced while it loaded
      const s = Math.max(228 / img.naturalWidth, 258 / img.naturalHeight);
      const w = img.naturalWidth * s, h = img.naturalHeight * s;
      g.save(); g.beginPath(); g.roundRect(14, 14, 228, 258, 6); g.clip();
      g.drawImage(img, 14 + (228 - w) / 2, 14 + (258 - h) / 2, w, h);
      g.restore();
      entry.tex.needsUpdate = true;
      wake();
    };
    img.src = url;
    return c;
  });
  function keepOnly(used) {
    for (const [id, entry] of looks) {
      if (used.has(entry)) continue;
      entry.gone = true; entry.tex.dispose(); entry.mat.dispose(); looks.delete(id);
    }
  }

  /* ---------- the prints ---------- */
  let cards = [];
  let kind = "off", goal = 0, mix = 0, clock = 0, last = 0, raf = 0, frames = 0;
  let groups = [], cells = [], buttons = [], hot = -1, wanted = -1, labelsOn = false;
  let open = [];
  const pointer = new THREE.Vector2(0, 0);
  let inside = false;

  function clearCards() {
    for (const c of cards) scene.remove(c.group);
    cards = [];
  }
  function addCard(entry, folder, i) {
    const group = new THREE.Group();
    const face = new THREE.Mesh(geo, entry.mat);
    const shadow = new THREE.Mesh(shadeGeo, shade); shadow.position.set(.1, -.14, -.1);
    group.add(shadow, face); scene.add(group);
    cards.push({ group, folder, i, a: rnd(0, 6.28), r: rnd(), h: rnd(-1, 1), spin: rnd(-1, 1), delay: rnd(0, .35) });
  }

  /* ---------- sizes ---------- */
  let W = 1, H = 1, halfW = 8, halfH = 5, ppw = 60;
  function measure() {
    W = Math.max(1, innerWidth); H = Math.max(1, innerHeight);
    renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 1.5));
    renderer.setSize(W, H, false);
    camera.aspect = W / H; camera.updateProjectionMatrix();
    halfH = Math.tan(THREE.MathUtils.degToRad(18)) * 18; halfW = halfH * camera.aspect;
    ppw = H / (2 * halfH);
  }

  /* Where each stack sits: the grid of cells that gives the largest prints in the layer's box. */
  function layout() {
    const n = groups.length, A = layer.getBoundingClientRect();
    cells = [];
    if (!n || A.width < 10 || A.height < 10) return;
    let best = null;
    for (let cols = 1; cols <= n; cols++) {
      const rows = Math.ceil(n / cols), cw = A.width / cols, ch = A.height / rows;
      const fs = cw < 150 ? 15 : cw < 220 ? 17 : 20;
      const label = fs * 2.3 + 28;
      const size = Math.min(ch - label - 22, cw * .55, 190, H * .26);
      if (!best || size > best.size) best = { cols, rows, cw, ch, fs, label, size };
    }
    const { cols, cw, ch, fs, label } = best;
    const size = Math.max(16, best.size);                 // a print's height on screen, in pixels
    for (let k = 0; k < n; k++) {
      const row = Math.floor(k / cols), col = k % cols;
      const inRow = Math.min(cols, n - row * cols);
      const x = A.left + (A.width - inRow * cw) / 2 + cw * (col + .5);
      const top = A.top + ch * row + Math.max(0, (ch - size - label - 22) / 2);
      const y = top + 14 + size / 2;
      const boxW = Math.min(cw - 10, Math.max(size * 1.3, 120));
      /* the open fan stays inside the window and clear of the next stack's resting area */
      const fanHalf = Math.max(size * .45, Math.min(size * 1.45, cw - boxW / 2 - 4));
      const shift = Math.min(Math.max(x, fanHalf + 12), W - fanHalf - 12) - x;
      cells.push({ x, y, size, fs, boxW, boxTop: top, boxH: size + 22 + label, fanHalf, shift,
        s: size / (1.5 * ppw), wx: (x - W / 2) / ppw, wy: (H / 2 - y) / ppw });
    }
  }

  /* ---------- the stacks' buttons ---------- */
  function placeButtons() {
    buttons.forEach((b, k) => {
      const c = cells[k];
      if (!c) return;
      const open = k === hot;
      const left = open ? c.x + c.shift - c.fanHalf - 8 : c.x - c.boxW / 2;
      const width = open ? (c.fanHalf + 8) * 2 : c.boxW;
      const lift = open ? c.size * .45 : 0;
      const L = layer.getBoundingClientRect();
      Object.assign(b.style, { left: (left - L.left).toFixed(1) + "px", top: (c.boxTop - lift - L.top).toFixed(1) + "px",
        width: width.toFixed(1) + "px", height: (c.boxH + lift).toFixed(1) + "px" });
      b.style.setProperty("--fs", c.fs + "px");
      b.style.setProperty("--label-top", (c.size + 22 + lift).toFixed(1) + "px");
      b.style.setProperty("--label-x", (c.x - left).toFixed(1) + "px");   // the name stays under its stack
      b.style.setProperty("--label-w", (c.boxW - 8).toFixed(1) + "px");
      b.classList.toggle("hot", open);
    });
  }
  function makeButtons() {
    layer.replaceChildren();
    buttons = groups.map((g, k) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "stack";
      const label = document.createElement("span"); label.className = "stack-label";
      const name = document.createElement("b"); name.textContent = g.label;
      const note = document.createElement("small"); note.textContent = g.note || "";
      label.append(name, note); b.append(label);
      b.title = g.label;
      const want = on => () => { wanted = on ? k : wanted === k ? -1 : wanted; settleHot(); };
      b.addEventListener("pointerenter", want(true));
      b.addEventListener("pointerleave", want(false));
      b.addEventListener("focus", want(true));
      b.addEventListener("blur", want(false));
      b.addEventListener("click", () => onOpen(g.key));
      layer.append(b);
      return b;
    });
    labelsOn = false;
    layer.classList.remove("on");
  }
  function settleHot() {
    const next = kind === "stacks" && mix > .95 ? wanted : -1;
    if (next === hot) return;
    hot = next; placeButtons(); wake();
  }

  /* ---------- one frame ---------- */
  const ease = x => x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
  const a = new THREE.Vector3(), b = new THREE.Vector3(), v = new THREE.Vector3();
  function frame(now) {
    raf = 0;
    if (kind === "off" || document.hidden) return;
    const calm = still();
    const dt = Math.min(.25, (now - last) / 1000 || .016); last = now;
    if (!calm) clock += dt;
    mix = calm ? goal : mix + Math.sign(goal - mix) * Math.min(Math.abs(goal - mix), dt / FLY_SECONDS);
    if (kind === "stacks" && (mix > .85) !== labelsOn) { labelsOn = mix > .85; layer.classList.toggle("on", labelsOn); }
    if (kind === "stacks" && mix > .95 && wanted !== hot) settleHot();
    const k = calm ? 1 : 1 - Math.pow(.002, dt);
    let busy = 0;
    open.forEach((o, f) => { const to = hot === f ? 1 : 0; open[f] += (to - o) * k; busy += Math.abs(to - open[f]); });

    for (const c of cards) {
      /* loose: a slow drifting cloud on the right, leaving room for the words on the left */
      const turn = c.a + clock * (.04 + c.r * .05);
      const rad = 2.6 + c.r * 6.4;
      const z = Math.sin(turn) * rad * .5 - 3.2;
      a.set(halfW * (.56 + Math.cos(turn) * rad * .052) + Math.max(0, z) * .5, c.h * halfH * .86 + Math.sin(turn * 1.7) * .3 - .4, z);
      if (!calm && inside && mix < .5) {                   // prints move out of the pointer's way
        v.copy(a).project(camera);
        const dx = v.x - pointer.x, dy = v.y - pointer.y, d = Math.hypot(dx * camera.aspect, dy);
        if (d < .45) { const push = (.45 - d) * 2.4; a.x += dx * push * 3; a.y += dy * push * 3; a.z += push; }
      }
      let t = 0, s = .62 + c.r * .45, top = 0, fan = 0;
      const cell = cells[c.folder];
      if (cell) {
        /* stacked, and fanned out while its stack is open */
        const per = cell.per;
        fan = open[c.folder] || 0; top = per > 1 ? c.i / (per - 1) : .5;
        const spread = Math.max(0, 2 * (cell.fanHalf - cell.size * .44)) / ppw;
        /* placed on the screen first, then pulled in by its depth, so a nearer print still lands where the layout says */
        const bz = c.i * .045 + fan * 1.7, depth = (18 - bz) / 18;
        b.set((cell.wx + Math.sin(c.a * 9) * .09 * cell.s + (top - .5) * fan * spread + fan * cell.shift / ppw) * depth,
          (cell.wy + c.i * .017 * cell.s + Math.sin(top * Math.PI) * fan * .5 * cell.s) * depth, bz);
        t = ease(THREE.MathUtils.clamp(mix * 1.35 - c.delay, 0, 1));
        s = THREE.MathUtils.lerp(s, cell.s, t);
      }
      c.group.position.lerpVectors(a, cell ? b : a, t);
      c.group.position.y += Math.sin(t * Math.PI) * (1.2 + c.h);
      c.group.rotation.set(
        THREE.MathUtils.lerp(Math.sin(turn * 2) * .35, -.1, t) + Math.sin(t * Math.PI) * c.spin,
        THREE.MathUtils.lerp(Math.cos(turn) * .75, cell ? -b.x * .012 : 0, t),
        THREE.MathUtils.lerp(c.spin * .5, Math.sin(c.a * 5) * .1 - (top - .5) * fan * .55, t));
      c.group.scale.setScalar(s);
    }
    const sway = inside && !calm && kind === "cloud" ? 1 : 0;   // the view holds still over the stacks
    if (calm) camera.position.set(0, 0, 18);
    else {
      camera.position.x += (pointer.x * 1.1 * sway - camera.position.x) * k * .6;
      camera.position.y += (pointer.y * .6 * sway - camera.position.y) * k * .6;
    }
    camera.lookAt(0, 0, 0);
    scene.background.copy(night).lerp(navy, ease(mix));
    scene.fog.color.copy(scene.background);
    renderer.render(scene, camera);
    frames++;

    const resting = kind === "stacks" ? mix === goal && busy < .01 && Math.hypot(camera.position.x, camera.position.y) < .01
      : calm;                                              // the loose cloud drifts unless motion is reduced
    if (!resting && !raf) raf = requestAnimationFrame(frame);
  }
  function wake() {
    if (kind === "off" || raf || document.hidden) return;
    last = performance.now();
    raf = requestAnimationFrame(frame);
  }

  /* ---------- what is shown ---------- */
  let shownCloud = null;
  function show(next) {
    kind = next;
    canvas.style.visibility = "visible";
    measure();
  }
  function cloud(urls) {
    const list = (urls || []).filter(Boolean);
    const id = list.join("\n") || "drawn";
    if (kind === "cloud" && shownCloud === id) return;
    show("cloud");
    shownCloud = id;
    groups = []; cells = []; open = []; hot = wanted = -1;
    layer.replaceChildren(); buttons = [];
    clearCards();
    const used = new Set();
    for (let n = 0; n < CLOUD_PRINTS; n++) {
      const entry = list.length ? photo(list[n % list.length]) : drawn(n % 10, Math.floor(n / 10) % 3);
      used.add(entry); addCard(entry, -1, n);
    }
    keepOnly(used);
    goal = 0; mix = 0;
    wake();
  }
  function stacks(list, { fly = false } = {}) {
    const again = kind === "stacks" && !fly;
    show("stacks");
    shownCloud = null;
    groups = list.slice();
    hot = -1;
    if (!again) wanted = -1;
    layout();
    makeButtons();
    const per = Math.max(1, Math.min(14, Math.floor(MAX_STACK_PRINTS / Math.max(1, groups.length))));
    clearCards();
    const used = new Set();
    groups.forEach((g, f) => {
      const urls = (g.urls || []).filter(Boolean).slice(0, 4);
      const count = Math.max(1, Math.min(per, g.count || urls.length || 1));
      if (cells[f]) cells[f].per = count;
      const entries = urls.length ? urls.map(photo) : [look("blank", () => blankPrint().c)];
      entries.forEach(e => used.add(e));
      for (let i = 0; i < count; i++) addCard(entries[(count - 1 - i) % entries.length], f, i);   // the newest on top
    });
    keepOnly(used);
    open = groups.map(() => 0);
    goal = 1;
    if (!fly || still()) { mix = 1; camera.position.set(0, 0, 18); }
    else mix = 0;
    placeButtons();
    if (mix === 1) { labelsOn = true; layer.classList.add("on"); }
    wake();
  }
  function hide() {
    kind = "off"; shownCloud = null;
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    canvas.style.visibility = "hidden";
    layer.replaceChildren(); buttons = []; groups = []; cells = []; open = []; hot = wanted = -1;
    clearCards();
    keepOnly(new Set());
  }

  /* ---------- the window ---------- */
  const onMove = e => {
    inside = true;
    pointer.set(e.clientX / W * 2 - 1, 1 - e.clientY / H * 2);
    if (kind === "cloud" && !still()) wake();             // the stacks do not follow the pointer
  };
  const onLeave = () => { inside = false; if (kind === "cloud") wake(); };
  const onResize = () => {
    if (kind === "off") return;
    measure();
    if (kind === "stacks") { layout(); cells.forEach((c, f) => { c.per = cards.filter(x => x.folder === f).length || 1; }); placeButtons(); }
    wake();
  };
  const onVisible = () => { if (!document.hidden) wake(); };
  const onContextLost = e => { e.preventDefault(); hide(); onLost(); };
  addEventListener("pointermove", onMove, { passive: true });
  document.addEventListener("pointerleave", onLeave);
  addEventListener("resize", onResize);
  document.addEventListener("visibilitychange", onVisible);
  canvas.addEventListener("webglcontextlost", onContextLost);
  canvas.style.visibility = "hidden";

  return {
    cloud, stacks, hide,
    get frames() { return frames; },
    get textures() { return renderer.info.memory.textures; },
    dispose() {
      hide();
      removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerleave", onLeave);
      removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", onVisible);
      canvas.removeEventListener("webglcontextlost", onContextLost);
      geo.dispose(); shadeGeo.dispose(); shade.dispose(); shadeTex.dispose();
      renderer.dispose();
    },
  };
}
