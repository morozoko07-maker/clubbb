/* Clubbb · Neon: a diagonal card conveyor in WebGL2 (three.js).
   Cards rest, then step one slot along a slanted line with a fast attack; the loop
   returns to its opening rest without a seam. In the readable band cards stay flat
   and sharp; leaving at the upper left their trailing edge lags, fans open and rises
   toward the lens, and a post pass adds a spectral split and a hue-shifted haze only
   where the cards fold. Cards entering at the lower right do the same, shorter.

   The cards are the page's own clubs and events, read from the .helix links, which
   stay in the page as the list a screen reader gets. */
import * as THREE from "./vendor/three.module.min.js";
import { startLevel, saveLevel, watcher } from "./neon-hero.js";

// card faces are painted in sRGB on a 2D canvas and the post pass writes straight to the screen,
// so keep every value as it is rather than converting through linear space
THREE.ColorManagement.enabled = false;

const SLOTS_MIN = 9;          // the conveyor always has at least nine slots
const SLOTS_MAX = 18;
const REST = 1.7;             // seconds a card rests in the band
const MOVE = 0.85;            // seconds a step takes
const CARD_W = 2.5, CARD_H = 3.2;
const TEX_W = 768, TEX_H = Math.round(TEX_W * CARD_H / CARD_W);

const css = (n, d) => getComputedStyle(document.documentElement).getPropertyValue(n).trim() || d;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const sstep = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
const attack = (u) => 1 - Math.pow(1 - clamp(u, 0, 1), 4);   // fast attack, soft landing

function palette() {
  return {
    bg: css("--bg", "#0b0b0c"), ink: css("--ink", "#f5f5f2"),
    cards: [css("--n1", "#ff3ea5"), css("--n2", "#3cf2a8"), css("--n3", "#2f4bff"), css("--n4", "#ffe01b"), css("--n5", "#ff4a1c")],
    headline: css("--headline", "Panchang"), title: css("--display", "Chubbo"), accent: css("--script", "Gambarino"), mono: css("--mono", "DM Mono"),
  };
}
function lum(hex) {
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || ""); if (!m) return 0;
  const c = [m[1], m[2], m[3]].map((x) => { const v = parseInt(x, 16) / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}
const inkOn = (bg) => (lum(bg) > 0.3 ? "#0b0b0c" : "#f7f7f2");

// --------------------------------------------------------------- card faces
function readCards(sec) {
  return Array.from(sec.querySelectorAll(".helix > a")).map((a) => {
    const t = (s) => (a.querySelector(s) || {}).textContent || "";
    const img = a.querySelector("img.card-img");
    const vis = a.querySelector(".card-vis");
    return {
      a, href: a.getAttribute("href"),
      kick: t(".card-kick").trim(), title: t("strong").trim(), desc: t(".card-desc").trim(),
      date: t(".card-date").trim(), initials: vis ? vis.getAttribute("data-initials") || "" : "",
      img: img ? img.getAttribute("src") : "",
    };
  });
}

// break text into lines that fit, shrinking the size until it fits the box
function fit(g, text, font, weight, maxW, maxH, big, small, lh) {
  for (let size = big; size >= small; size -= 4) {
    g.font = `${weight} ${size}px ${font}`;
    const words = text.split(/\s+/).filter(Boolean), lines = [];
    let line = "", ok = true;
    for (const w of words) {
      const next = line ? line + " " + w : w;
      if (g.measureText(next).width <= maxW) { line = next; continue; }
      if (line) lines.push(line);
      line = w;
      if (g.measureText(w).width > maxW) { ok = false; break; }
    }
    if (line) lines.push(line);
    if (ok && lines.length * size * lh <= maxH) return { size, lines };
  }
  g.font = `${weight} ${small}px ${font}`;
  return { size: small, lines: [text] };
}

function paintFace(g, card, kind, color, P, n, total, glyph, photo) {
  const W = TEX_W, H = TEX_H, pad = 46;
  const ink = kind === "glyph" ? "#f5f5f2" : photo ? "#f7f7f2" : inkOn(color);
  g.save();
  g.clearRect(0, 0, W, H);
  g.fillStyle = kind === "glyph" ? "#111113" : color;
  g.fillRect(0, 0, W, H);
  if (photo) {
    const k = Math.max(W / photo.width, H / photo.height), w = photo.width * k, h = photo.height * k;
    g.drawImage(photo, (W - w) / 2, (H - h) / 2, w, h);
    const gr = g.createLinearGradient(0, H * 0.45, 0, H);
    gr.addColorStop(0, "rgba(0,0,0,0)"); gr.addColorStop(1, "rgba(0,0,0,.82)");
    g.fillStyle = gr; g.fillRect(0, 0, W, H);
  }
  g.fillStyle = ink; g.textBaseline = "alphabetic";
  // corner labels
  g.font = `500 22px ${P.mono}`;
  g.textAlign = "left"; g.fillText((card.kick || "Clubbb").toUpperCase(), pad, pad + 14);
  g.textAlign = "right"; g.fillText(String(n + 1).padStart(2, "0") + " / " + String(total).padStart(2, "0"), W - pad, pad + 14);
  g.globalAlpha = 0.85; g.textAlign = "left";
  g.fillText((card.date || "CLUBBB · " + new Date().getFullYear()).toUpperCase(), pad, H - pad);
  g.textAlign = "right"; g.fillText("→", W - pad, H - pad);
  g.globalAlpha = 1;

  if (kind === "glyph") {
    // one big mark that changes on the beat
    const r = fit(g, glyph || card.initials || "C", P.headline, 800, W - pad * 2, H * 0.5, 420, 80, 1);
    g.textAlign = "center"; g.fillStyle = color; g.font = `800 ${r.size}px ${P.headline}`;
    g.fillText(r.lines.join(" "), W / 2, H / 2 + r.size * 0.36);
    g.fillStyle = ink; g.font = `400 40px ${P.accent}`;
    g.fillText(card.title, W / 2, H - pad - 70, W - pad * 2);
  } else if (kind === "vertical") {
    // the headline set vertically down the right side
    g.save();
    g.translate(W - pad - 4, pad + 70); g.rotate(Math.PI / 2);
    const r = fit(g, card.title.toUpperCase(), P.title, 700, H - pad * 2 - 150, W * 0.62, 150, 54, 0.98);
    g.textAlign = "left"; g.font = `700 ${r.size}px ${P.title}`;
    r.lines.forEach((l, i) => g.fillText(l, 0, r.size * 0.82 + i * r.size * 0.98));
    g.restore();
    g.font = `400 34px ${P.accent}`; g.textAlign = "left";
    const d = fit(g, card.desc, P.accent, 400, W * 0.38, H * 0.3, 38, 24, 1.2);
    g.font = `400 ${d.size}px ${P.accent}`;
    d.lines.slice(0, 5).forEach((l, i) => g.fillText(l, pad, H - pad - 70 - (Math.min(5, d.lines.length) - 1 - i) * d.size * 1.2));
  } else {
    // headline card: the title big and wide, a line of detail under it
    const top = photo ? H * 0.52 : pad + 110;
    const r = fit(g, card.title.toUpperCase(), P.headline, 800, W - pad * 2, photo ? H * 0.3 : H * 0.5, 128, 40, 1.02);
    g.textAlign = "left"; g.font = `800 ${r.size}px ${P.headline}`;
    r.lines.forEach((l, i) => g.fillText(l, pad, top + r.size * 0.86 + i * r.size * 1.02));
    g.font = `400 38px ${P.accent}`;
    const d = fit(g, card.desc, P.accent, 400, W - pad * 2, H * 0.16, 40, 26, 1.2);
    g.font = `400 ${d.size}px ${P.accent}`;
    d.lines.slice(0, 3).forEach((l, i) => g.fillText(l, pad, H - pad - 70 - (Math.min(3, d.lines.length) - 1 - i) * d.size * 1.2));
  }
  g.restore();
}

// ---------------------------------------------------------------- shaders
const CARD_VS = /* glsl */ `
uniform float uFold, uLag, uSide;
uniform vec2 uDirL;
varying vec2 vUv;
varying float vFold;
void main(){
  vUv = uv;
  vec3 p = position;
  vec2 dl = uDirL;                                   // direction of travel, in the card's own plane
  float along = dot(p.xy, dl) / ${(Math.hypot(CARD_W, CARD_H) * 0.5).toFixed(3)};
  float t = clamp(0.5 - 0.5 * along, 0.0, 1.0);      // 0 at the leading edge, 1 at the trailing edge
  float f = uFold;
  float bend = f * t * t;
  vec2 perp = vec2(-dl.y, dl.x);
  p.xy -= dl * bend * uLag;                          // the trailing edge lags behind
  p.xy += perp * bend * 0.55 * uSide;                // and fans open
  p.z  += bend * 2.4 + f * sin(t * 3.14159) * 0.35;  // and rises toward the lens
  vFold = clamp(f * (0.2 + 0.8 * t), 0.0, 1.0);
  gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
}`;
const CARD_FS = /* glsl */ `
uniform sampler2D map;
uniform float uAlpha, uPass, uSplit;
varying vec2 vUv;
varying float vFold;
void main(){
  if (uPass > 0.5) { gl_FragColor = vec4(vFold * uAlpha, uAlpha, 0.0, 1.0); return; }
  vec4 c = texture2D(map, vUv);
  if (uSplit > 0.5 && vFold > 0.01) {                 // drawn straight to the screen: the colours part as the card folds
    vec2 o = vec2(0.012, 0.05) * vFold;
    c.r = texture2D(map, vUv + o).r; c.b = texture2D(map, vUv - o).b;
  }
  gl_FragColor = vec4(c.rgb, uAlpha);
}`;
const POST_VS = /* glsl */ `varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`;
const POST_FS = /* glsl */ `
uniform sampler2D tCol, tMask;
uniform vec2 uDir, uPx;
uniform float uGlass, uFlare, uHaze, uTime;
varying vec2 vUv;
vec3 hue(vec3 c, float a){                              // rotate hue around the grey axis
  const vec3 k = vec3(0.57735);
  float ca = cos(a), sa = sin(a);
  return c * ca + cross(k, c) * sa + k * dot(k, c) * (1.0 - ca);
}
float h1(vec2 p){ return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453); }
void main(){
  vec2 uv = vUv;
  // the fold mask, softened so the effect has a falloff
  float m = 0.0;
#ifdef LITE
  for (int i = -1; i <= 1; i++) for (int j = -1; j <= 1; j++)
    m += texture2D(tMask, uv + vec2(float(i), float(j)) * uPx * 9.0).r;
  m /= 9.0;
#else
  for (int i = -2; i <= 2; i++) for (int j = -2; j <= 2; j++)
    m += texture2D(tMask, uv + vec2(float(i), float(j)) * uPx * 6.0).r;
  m /= 25.0;
#endif
  float mc = texture2D(tMask, uv).r;
  // colour is premultiplied, so the page shows through between the cards
  vec4 base = texture2D(tCol, uv);
  vec4 col = base;
  if (m > 0.002) {
    // glass smear along the conveyor, split into three spectra
    vec2 perp = vec2(-uDir.y, uDir.x);
    vec2 split = perp * m * 0.012 * uGlass + uDir * m * 0.006 * uGlass;
    vec4 acc = vec4(0.0);
    for (int i = 0; i < TAPS; i++) {
      float k = float(i) / float(TAPS - 1) - 0.15;
      vec2 o = uDir * k * m * 0.085 * uGlass;
      vec4 sr = texture2D(tCol, uv + o * 1.18 + split), sg = texture2D(tCol, uv + o), sb = texture2D(tCol, uv + o * 0.82 - split);
      acc += vec4(sr.r, sg.g, sb.b, max(sr.a, max(sg.a, sb.a)));
    }
    acc /= float(TAPS);
    col = mix(base, acc, smoothstep(0.0, 0.18, m));
    // a hue-shifted haze, only where the cards fold
    vec3 hz = vec3(0.0);
    for (int i = 0; i < HAZE; i++) {
      float a = float(i) * 6.28318 / float(HAZE);
      hz += texture2D(tCol, uv + vec2(cos(a), sin(a)) * uPx * 38.0 + uDir * m * 0.04).rgb;
    }
    hz /= float(HAZE);
    col.rgb += max(hue(hz, 1.4 + m * 2.2), 0.0) * m * 0.75 * uHaze;
    // the flare: a bright streak where the fold is steepest
    float edge = clamp(length(vec2(dFdx(m), dFdy(m))) * 60.0, 0.0, 1.0);
    col.rgb += vec3(1.0, 0.96, 0.92) * edge * (0.35 + mc) * 0.55 * uFlare;
    col.rgb += vec3(0.9, 0.95, 1.0) * pow(m, 3.0) * 0.18 * uFlare;
  }
  col.rgb += (h1(gl_FragCoord.xy + fract(uTime)) - 0.5) * 0.03 * col.a;   // grain
  col = clamp(col, 0.0, 1.0);
  gl_FragColor = vec4(col.rgb, max(col.a, max(col.r, max(col.g, col.b))));
}`;

// -------------------------------------------------------------------- mount
export function mount(sec, opts = {}) {
  const stageHost = sec.querySelector(".spiral-stage");
  const source = readCards(sec);
  if (!stageHost || !source.length) return { destroy() {} };

  const flat = () => { sec.classList.add("is-flat"); return { destroy() { sec.classList.remove("is-flat"); } }; };
  const probe = document.createElement("canvas");
  if (!probe.getContext("webgl2")) return flat();     // no WebGL2: a still grid instead of a hole

  // ---- DOM: stage, corner labels, play button, live region
  const title = (sec.querySelector(".spiral-title") || {}).textContent || "Clubs & Events";
  const stage = document.createElement("div");
  stage.className = "neon-stage";
  stage.tabIndex = 0;
  stage.setAttribute("role", "region");
  stage.setAttribute("aria-roledescription", "carousel");
  stage.setAttribute("aria-label", title + ". Space plays or pauses, arrow keys step, Enter opens the card in front.");
  const month = new Date().toLocaleString("en", { month: "short" }).toUpperCase();
  stage.innerHTML =
    '<canvas class="neon-gl" aria-hidden="true"></canvas>' +
    '<span class="neon-corner tl mono" aria-hidden="true">Clubbb Nº' + String(new Date().getMonth() + 1).padStart(2, "0") + "</span>" +
    '<span class="neon-corner tr mono" aria-hidden="true"></span>' +
    '<span class="neon-corner bl mono" aria-hidden="true">' + month + " " + new Date().getFullYear() + "</span>" +
    '<span class="neon-corner br mono" aria-hidden="true"></span>' +
    '<button type="button" class="neon-play mono" aria-pressed="false">Pause</button>' +
    '<p class="sr-only" aria-live="polite"></p>';
  stage.querySelector(".tr").textContent = title;
  stageHost.appendChild(stage);
  sec.classList.add("neon-on");
  const cv = stage.querySelector(".neon-gl"), counter = stage.querySelector(".br"), live = stage.querySelector("[aria-live]"), playBtn = stage.querySelector(".neon-play");
  // the links stay for screen readers; keyboard users drive the stage instead
  source.forEach((c) => { c._tab = c.a.getAttribute("tabindex"); c.a.tabIndex = -1; });

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas: cv, antialias: true, alpha: true, powerPreference: "high-performance" });
  } catch (e) {
    stage.remove(); sec.classList.remove("neon-on");
    source.forEach((c) => (c._tab == null ? c.a.removeAttribute("tabindex") : c.a.setAttribute("tabindex", c._tab)));
    return flat();
  }
  renderer.outputColorSpace = THREE.LinearSRGBColorSpace;

  // slow devices start at half resolution; a stutter later drops there too
  const nav = navigator;
  // phones, and anything too slow for the glass effect, draw the cards straight to the screen: sharp, and far cheaper
  const small = Math.min(screen.width, screen.height) < 600;
  let level = small ? 2 : startLevel(), gap = 0, sharp = 2;
  const DPR = [1.75, 1.25];
  const defs = (l) => (l ? { LITE: 1, TAPS: 6, HAZE: 3 } : { TAPS: 10, HAZE: 6 });
  if (level > 1 && !small) saveLevel(level);

  let P = palette();
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 100);
  camera.position.set(0, 0, 14);
  const group = new THREE.Group();
  scene.add(group);

  // ---- slots: repeat the cards until there are at least nine
  const N = clamp(Math.max(SLOTS_MIN, source.length), SLOTS_MIN, SLOTS_MAX);
  const slots = [];
  const geo = new THREE.PlaneGeometry(CARD_W, CARD_H, small ? 14 : 28, small ? 18 : 36);
  const shared = { uPass: { value: 0 }, uSplit: { value: 0 } };
  let plainIdx = 0;
  for (let i = 0; i < N; i++) {
    const card = source[i % source.length];
    let kind = "headline";
    if (!card.img) { const k = plainIdx++ % 4; kind = k === 1 ? "glyph" : k === 3 ? "vertical" : "headline"; }
    const can = document.createElement("canvas"); can.width = TEX_W; can.height = TEX_H;
    const tex = new THREE.CanvasTexture(can);
    tex.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
    const mat = new THREE.ShaderMaterial({
      vertexShader: CARD_VS, fragmentShader: CARD_FS, transparent: true, depthWrite: true,
      uniforms: { map: { value: tex }, uFold: { value: 0 }, uLag: { value: 1 }, uSide: { value: 1 }, uDirL: { value: new THREE.Vector2(-1, 0) }, uAlpha: { value: 1 }, uPass: shared.uPass, uSplit: shared.uSplit },
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.userData.slot = i;
    group.add(mesh);
    slots.push({ card, kind, can, g: can.getContext("2d"), tex, mat, mesh, color: P.cards[i % P.cards.length], photo: null, glyph: 0 });
  }
  const marks = source.map((c) => c.initials || (c.title || "C").slice(0, 2).toUpperCase()).filter(Boolean);
  function paint(s) {
    paintFace(s.g, s.card, s.kind, s.color, P, slots.indexOf(s) % source.length, source.length, marks[s.glyph % marks.length], s.photo);
    s.tex.needsUpdate = true;
  }
  function paintAll() { slots.forEach(paint); }
  paintAll();
  slots.forEach((s) => {
    if (!s.card.img) return;
    const im = new Image(); im.decoding = "async";
    im.onload = () => { s.photo = im; paint(s); };
    im.src = s.card.img;
  });
  if (document.fonts) {
    Promise.all([P.headline, P.title, P.accent, P.mono].map((f) => document.fonts.load(`700 40px ${f}`).catch(() => {}))).then(paintAll);
  }

  // ---- post pass
  const rtOpts = { type: THREE.HalfFloatType, depthBuffer: true };
  const rtCol = new THREE.WebGLRenderTarget(4, 4, rtOpts);
  const rtMask = new THREE.WebGLRenderTarget(4, 4, { type: THREE.HalfFloatType, depthBuffer: true });
  const postU = {
    tCol: { value: rtCol.texture }, tMask: { value: rtMask.texture }, uDir: { value: new THREE.Vector2(-0.87, 0.49) },
    uPx: { value: new THREE.Vector2(1, 1) }, uTime: { value: 0 },
    uGlass: { value: 0.5 }, uFlare: { value: 0.6 }, uHaze: { value: 0.5 },   // glitch strength of the moving cards
  };
  const post = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({ vertexShader: POST_VS, fragmentShader: POST_FS, uniforms: postU, defines: defs(level), depthTest: false, depthWrite: false }));
  const postScene = new THREE.Scene(); postScene.add(post);
  const postCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);

  // ---- layout: the slanted line, fitted to the stage
  const D = new THREE.Vector2(-0.87, 0.49);
  let spacing = 2.3, cardScale = 1, W = 1, H = 1;
  function size() {
    // the canvas is taller than its section, so cards run over the edges instead of being cut;
    // the lens widens to match, which keeps the cards the same size
    const stageH = Math.max(1, stage.clientHeight);
    W = Math.max(1, cv.clientWidth); H = Math.max(1, cv.clientHeight);
    const dpr = Math.min(level > 1 ? sharp : DPR[level], window.devicePixelRatio || 1);
    renderer.setPixelRatio(dpr);
    renderer.setSize(W, H, false);
    const bw = Math.round(W * dpr), bh = Math.round(H * dpr);
    if (level < 2) { rtCol.setSize(bw, bh); rtMask.setSize(Math.max(1, bw >> 1), Math.max(1, bh >> 1)); }
    postU.uPx.value.set(1 / bw, 1 / bh);
    camera.aspect = W / H;
    camera.fov = 2 * Math.atan(Math.tan(Math.PI / 12) * H / stageH) * 180 / Math.PI;
    camera.updateProjectionMatrix();
    // narrow screens: steeper line, smaller cards
    const aspect = W / stageH;
    if (aspect < 0.9) D.set(-0.55, 0.835); else D.set(-0.87, 0.49);
    D.normalize();
    postU.uDir.value.copy(D);
    cardScale = clamp(aspect / 1.35, 0.62, 1);
    spacing = (aspect < 0.9 ? 2.45 : 2.85) * cardScale;
    group.scale.setScalar(cardScale);
  }
  size();
  const ro = new ResizeObserver(size); ro.observe(stage);

  // ---- motion
  const reduced = !!opts.reduced;
  let playing = !reduced, clock = 0, offset = 0, manualFrom = 0, manualTo = 0, manualT = 1, lastFront = -1, vel = 0;
  function setPlaying(v) {
    playing = v;
    playBtn.textContent = v ? "Pause" : "Play";
    playBtn.setAttribute("aria-pressed", v ? "false" : "true");
    playBtn.setAttribute("aria-label", v ? "Pause the cards" : "Play the cards");
    if (v) { clock = Math.round(offset) * (REST + MOVE); manualT = 1; }   // resume from the card in front
  }
  setPlaying(playing);
  function step(d) {
    if (playing) setPlaying(false);
    manualFrom = offset; manualTo = Math.round(manualT < 1 ? manualTo : offset) + d; manualT = 0;
    announce = true;
  }
  let announce = false;
  function frontIndex() { return ((Math.round(offset) % N) + N) % N; }

  function layout(dt) {
    const prev = offset;
    if (playing) {
      clock += dt;
      const period = REST + MOVE, k = Math.floor(clock / period), u = (clock - k * period - REST) / MOVE;
      offset = k + attack(u);
    } else if (manualT < 1) {
      manualT = Math.min(1, manualT + dt / MOVE);
      offset = manualFrom + (manualTo - manualFrom) * attack(manualT);
    }
    vel = vel * 0.8 + (Math.abs(offset - prev) / Math.max(dt, 1e-3)) * 0.2;
    const lagK = 0.7 + Math.min(vel, 3) * 0.55;
    for (let i = 0; i < N; i++) {
      const s = slots[i];
      let x = i - offset;
      x = ((x % N) + N) % N; if (x >= N / 2) x -= N;   // slot position, centred on the band
      const exit = sstep(1.35, 3.7, -x), enter = sstep(1.9, 4.1, x) * 0.55;
      const fold = Math.max(exit, enter);
      const d = -x * spacing / cardScale;
      const m = s.mesh;
      m.position.set(D.x * d, D.y * d, -Math.abs(x) * 0.06 + exit * 1.6);   // the card in the band sits on top
      m.rotation.set(0, 0, -0.12 + exit * 0.18);
      // direction of travel in the card's own plane
      const c = Math.cos(-m.rotation.z), sn = Math.sin(-m.rotation.z);
      s.mat.uniforms.uDirL.value.set(D.x * c - D.y * sn, D.x * sn + D.y * c);
      s.mat.uniforms.uFold.value = fold;
      s.mat.uniforms.uLag.value = lagK * (exit > enter ? 1.6 : 0.9);
      s.mat.uniforms.uSide.value = exit > enter ? 1 : -1;
      s.mat.uniforms.uAlpha.value = 1 - sstep(3.55, 4.35, Math.abs(x));
      m.visible = Math.abs(x) < 4.45;
      m.renderOrder = Math.round(10 - Math.abs(x) * 2);
    }
    const f = frontIndex();
    if (f !== lastFront) {
      lastFront = f;
      const card = slots[f].card;
      counter.textContent = String((f % source.length) + 1).padStart(2, "0") + " / " + String(source.length).padStart(2, "0");
      // the glyph cards change mark on the beat
      if (level < 2) slots.forEach((s) => { if (s.kind === "glyph") { s.glyph++; paint(s); } });
      if (announce) { live.textContent = card.title + (card.kick ? ", " + card.kick : "") + ". " + counter.textContent; announce = false; }
    }
  }

  // ---- input
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  function hit(e) {
    const r = cv.getBoundingClientRect();
    ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    const hits = ray.intersectObjects(group.children, false);
    for (const h of hits) {
      const s = slots[h.object.userData.slot];
      if (s.mat.uniforms.uFold.value < 0.35 && s.mat.uniforms.uAlpha.value > 0.5) return s;   // only readable cards open
    }
    return null;
  }
  let down = null;
  const onDown = (e) => { down = e.target.closest("button") ? null : { x: e.clientX, y: e.clientY }; };
  const onUp = (e) => {
    if (!down || Math.hypot(e.clientX - down.x, e.clientY - down.y) > 8) return (down = null);
    down = null;
    const s = hit(e); if (s) s.card.a.click();
  };
  const onMove = (e) => { stage.style.cursor = hit(e) ? "pointer" : "default"; };
  const onKey = (e) => {
    if (e.target !== stage) return;
    if (e.key === " ") { e.preventDefault(); setPlaying(!playing); }
    else if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); step(1); }
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); step(-1); }
    else if (e.key === "Enter") { e.preventDefault(); slots[frontIndex()].card.a.click(); }
  };
  const onPlay = () => setPlaying(!playing);
  stage.addEventListener("pointerdown", onDown);
  stage.addEventListener("pointerup", onUp);
  stage.addEventListener("pointermove", onMove);
  stage.addEventListener("keydown", onKey);
  playBtn.addEventListener("click", onPlay);

  // ---- render loop: stops off screen and in hidden tabs
  let onScreen = true, raf = 0, last = performance.now(), alive = true;
  const io = new IntersectionObserver((es) => { onScreen = es[0].isIntersecting; if (onScreen) kick(); }, { threshold: 0 });
  io.observe(cv);
  const onVis = () => { if (!document.hidden) kick(); };
  document.addEventListener("visibilitychange", onVis);
  // the browser may drop the graphics context of a background tab: repaint when it comes back
  const onRestore = () => { paintAll(); size(); kick(); };
  cv.addEventListener("webglcontextrestored", onRestore);
  const watch = watcher(26, (avg) => {
    if (level < 2) {
      level++; saveLevel(level);
      if (level < 2) { post.material.defines = defs(level); post.material.needsUpdate = true; }
      size();
    } else if (sharp > 1.5) { sharp = 1.5; size(); }
    else if (!gap && !small) gap = 30;                      // lightest already: 30 frames a second
    else if (avg > 120) { api.destroy(); sec.classList.add("is-flat"); }   // no usable graphics: a plain grid of the same cards
  });
  function kick() { if (!raf && alive) { last = performance.now(); watch.reset(); raf = requestAnimationFrame(frame); } }
  function frame(now) {
    raf = 0;
    if (!alive || !onScreen || document.hidden) return;
    if (document.body.classList.contains("menu-open")) { last = now; raf = requestAnimationFrame(frame); return; }   // covered by the menu
    raf = requestAnimationFrame(frame);
    if (gap && now - last < gap) return;
    watch.add(gap ? Math.max(0, now - last - gap + 16) : now - last);
    if (!alive) return;
    const dt = Math.min(0.1, (now - last) / 1000); last = now;
    layout(dt);
    postU.uTime.value = (postU.uTime.value + dt) % 60;   // own clock: it stops while the tab is hidden
    renderer.setClearColor(0x000000, 0);
    shared.uPass.value = 0; shared.uSplit.value = level > 1 ? 1 : 0;
    if (level > 1) { renderer.setRenderTarget(null); renderer.render(scene, camera); return; }
    renderer.setRenderTarget(rtCol); renderer.clear(); renderer.render(scene, camera);
    renderer.setClearColor(0x000000, 1);
    shared.uPass.value = 1; renderer.setRenderTarget(rtMask); renderer.clear(); renderer.render(scene, camera);
    renderer.setClearColor(0x000000, 0); renderer.setRenderTarget(null); renderer.render(postScene, postCam);
  }
  const api = {
    recolor() {
      P = palette();
      slots.forEach((s, i) => { s.color = P.cards[i % P.cards.length]; });
      paintAll();
    },
    destroy() {
      alive = false; cancelAnimationFrame(raf);
      io.disconnect(); ro.disconnect();
      document.removeEventListener("visibilitychange", onVis);
      slots.forEach((s) => { s.tex.dispose(); s.mat.dispose(); });
      geo.dispose(); post.geometry.dispose(); post.material.dispose(); rtCol.dispose(); rtMask.dispose();
      renderer.dispose();
      stage.remove(); sec.classList.remove("neon-on");
      source.forEach((c) => (c._tab == null ? c.a.removeAttribute("tabindex") : c.a.setAttribute("tabindex", c._tab)));
    },
  };
  kick();
  return api;
}
