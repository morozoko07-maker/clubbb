/* Clubbb · Neon landing: a slowly morphing chrome blob with a thin-film rainbow sheen,
   and three small satellites. Follows the pointer; holds still for reduced motion;
   stops off screen. Without WebGL2 the CSS blob behind it shows instead. */
import * as THREE from "./vendor/three.module.min.js";

THREE.ColorManagement.enabled = false;

const NOISE = /* glsl */ `
vec3 hash3(vec3 p){ p = vec3(dot(p,vec3(127.1,311.7,74.7)), dot(p,vec3(269.5,183.3,246.1)), dot(p,vec3(113.5,271.9,124.6)));
  return -1.0 + 2.0 * fract(sin(p) * 43758.5453123); }
float noise(vec3 p){ vec3 i = floor(p), f = fract(p), u = f*f*(3.0-2.0*f);
  return mix(mix(mix(dot(hash3(i),f), dot(hash3(i+vec3(1,0,0)),f-vec3(1,0,0)),u.x),
                 mix(dot(hash3(i+vec3(0,1,0)),f-vec3(0,1,0)), dot(hash3(i+vec3(1,1,0)),f-vec3(1,1,0)),u.x),u.y),
             mix(mix(dot(hash3(i+vec3(0,0,1)),f-vec3(0,0,1)), dot(hash3(i+vec3(1,0,1)),f-vec3(1,0,1)),u.x),
                 mix(dot(hash3(i+vec3(0,1,1)),f-vec3(0,1,1)), dot(hash3(i+vec3(1,1,1)),f-vec3(1,1,1)),u.x),u.y),u.z); }`;
const VS = /* glsl */ `
uniform float uTime, uAmp;
varying vec3 vN, vV, vP;
${NOISE}
float field(vec3 p){ return noise(p * 1.1 + uTime * 0.18) * 0.6 + noise(p * 2.3 - uTime * 0.11) * 0.25; }
void main(){
  vec3 p = position;
  float d = field(p) * uAmp;
  vec3 q = p + normal * d;
  // normal from the displaced field, by finite differences
  vec3 t = normalize(cross(normal, vec3(0.0, 1.0, 0.0001)));
  vec3 b = normalize(cross(normal, t));
  float e = 0.02;
  vec3 qa = (p + t * e) + normal * field(p + t * e) * uAmp;
  vec3 qb = (p + b * e) + normal * field(p + b * e) * uAmp;
  vec3 n = normalize(cross(qa - q, qb - q));
  if (dot(n, normal) < 0.0) n = -n;
  vec4 wp = modelMatrix * vec4(q, 1.0);
  vP = wp.xyz;
  vN = normalize(mat3(modelMatrix) * n);
  vV = normalize(cameraPosition - wp.xyz);
  gl_Position = projectionMatrix * viewMatrix * wp;
}`;
const FS = /* glsl */ `
uniform float uTime;
uniform vec3 uA, uB, uC;
varying vec3 vN, vV, vP;
vec3 film(float t){ return 0.5 + 0.5 * cos(6.28318 * (vec3(1.0) * t + vec3(0.0, 0.33, 0.67))); }
void main(){
  vec3 n = normalize(vN), v = normalize(vV);
  float ndv = clamp(dot(n, v), 0.0, 1.0);
  vec3 r = reflect(-v, n);
  // a studio of soft lights and dark gaps: what makes chrome read as chrome
  float sky = smoothstep(-0.2, 0.9, r.y);
  float band = smoothstep(0.08, 0.0, abs(r.y - 0.18)) + smoothstep(0.05, 0.0, abs(r.x + 0.55)) * 0.6;
  vec3 env = mix(vec3(0.02), vec3(0.85, 0.88, 0.95), sky * 0.75) + band * 0.9;
  env += uA * smoothstep(0.4, 1.0, -r.x) * 0.55 + uB * smoothstep(0.3, 1.0, r.x) * 0.5 + uC * smoothstep(0.5, 1.0, -r.y) * 0.4;
  // thin-film rainbow, strongest at grazing angles
  float fres = pow(1.0 - ndv, 2.2);
  vec3 iri = film(ndv * 1.6 + vP.y * 0.25 + uTime * 0.05);
  vec3 col = mix(env, env * iri * 1.6, 0.35 + fres * 0.5);
  col += iri * fres * 0.55;
  col += pow(max(dot(r, normalize(vec3(-0.4, 0.8, 0.5))), 0.0), 60.0) * 1.2;   // hot highlight
  gl_FragColor = vec4(col, 1.0);
}`;

// how much this device can draw: 0 full, 1 lighter, 2 lightest. Remembered while the browser tab is open.
const KEY = "clubbb-gl";
export function startLevel() {
  let l = 0;
  try { l = +sessionStorage.getItem(KEY) || 0; } catch (e) {}
  const n = navigator, small = Math.min(screen.width, screen.height) < 600;
  if (small || (n.deviceMemory && n.deviceMemory <= 4) || (n.hardwareConcurrency && n.hardwareConcurrency <= 4)) l = Math.max(l, 1);
  return Math.min(2, l);
}
export function saveLevel(l) { try { sessionStorage.setItem(KEY, l); } catch (e) {} if (l > 1) document.documentElement.setAttribute("data-gl", "low"); }
// average frame time over about a second; calls back when it stays too slow
export function watcher(slowMs, onSlow) {
  let sum = 0, n = 0, bad = 0, skip = 8;                    // the first frames are always slow while the page loads
  return {
    reset() { sum = n = bad = 0; skip = 8; },
    add(ms) {
      if (skip) { skip--; return; }
      if (ms > 1200) return;
      sum += ms; n++;
      if (sum < 900) return;
      const avg = sum / n; sum = n = 0;
      if (avg > slowMs) { if (++bad >= 2) { bad = 0; skip = 6; onSlow(avg); } } else bad = 0;
    },
  };
}

const css = (n, d) => getComputedStyle(document.documentElement).getPropertyValue(n).trim() || d;

export function mount(host, opts = {}) {
  const cv = host.querySelector(".nh-gl");
  if (!cv || !document.createElement("canvas").getContext("webgl2")) return { destroy() {} };
  let renderer;
  try { renderer = new THREE.WebGLRenderer({ canvas: cv, antialias: true, alpha: true, powerPreference: "high-performance" }); }
  catch (e) { return { destroy() {} }; }
  renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
  renderer.setClearColor(0x000000, 0);
  host.classList.add("has-gl");

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 50);
  camera.position.set(0, 0, 7.5);
  const U = {
    uTime: { value: 0 }, uAmp: { value: 0.55 },
    uA: { value: new THREE.Color(css("--n1", "#ff3ea5")) }, uB: { value: new THREE.Color(css("--n3", "#2f4bff")) }, uC: { value: new THREE.Color(css("--n2", "#3cf2a8")) },
  };
  const mat = new THREE.ShaderMaterial({ vertexShader: VS, fragmentShader: FS, uniforms: U });
  const blob = new THREE.Mesh(new THREE.SphereGeometry(1.35, 150, 100), mat);
  scene.add(blob);
  // satellites: small chrome pebbles on slow orbits
  const smallU = Object.assign({}, U, { uAmp: { value: 0.35 } });
  const smallMat = new THREE.ShaderMaterial({ vertexShader: VS, fragmentShader: FS, uniforms: smallU });
  const sats = [0.22, 0.16, 0.12].map((s, i) => {
    const m = new THREE.Mesh(new THREE.SphereGeometry(s, 32, 22), smallMat);
    m.userData = { r: 2.0 + i * 0.35, sp: 0.35 - i * 0.08, ph: i * 2.1, tilt: 0.5 - i * 0.4 };
    scene.add(m); return m;
  });

  let level = startLevel(), gap = 0, frozen = false;
  const DPR = [1.75, 1.25, 0.85];
  if (level > 1) saveLevel(level);
  function size() {
    const r = cv.getBoundingClientRect();
    renderer.setPixelRatio(Math.min(DPR[level], window.devicePixelRatio || 1));
    renderer.setSize(Math.max(1, r.width), Math.max(1, r.height), false);
    camera.aspect = Math.max(1, r.width) / Math.max(1, r.height);
    camera.position.z = camera.aspect < 0.8 ? 10 : 7.5;
    camera.updateProjectionMatrix();
  }
  size();
  const ro = new ResizeObserver(size); ro.observe(cv);

  let mx = 0, my = 0, tx = 0, ty = 0;
  const onMove = (e) => { tx = (e.clientX / innerWidth - 0.5) * 2; ty = (e.clientY / innerHeight - 0.5) * 2; };
  window.addEventListener("pointermove", onMove, { passive: true });

  const still = !!opts.reduced;
  let alive = true, on = true, raf = 0, t = 3, last = performance.now();
  const io = new IntersectionObserver((es) => { on = es[0].isIntersecting; if (on) kick(); });
  io.observe(cv);
  const onVis = () => { if (!document.hidden) kick(); };
  document.addEventListener("visibilitychange", onVis);
  cv.addEventListener("webglcontextrestored", () => { size(); kick(); });
  const watch = watcher(26, (avg) => {
    if (level < 2) { level++; saveLevel(level); size(); }
    else if (!gap) gap = 30;                                // lightest already: 30 frames a second
    else if (avg > 55) frozen = true;                       // still too slow: hold the picture
  });
  function kick() { if (!raf && alive) { watch.reset(); last = performance.now(); raf = requestAnimationFrame(frame); } }
  function frame(now) {
    raf = 0;
    if (!alive || !on || document.hidden) return;
    if (document.body.classList.contains("menu-open")) { last = now; raf = requestAnimationFrame(frame); return; }   // covered by the menu
    if (gap && now - last < gap && !frozen) { raf = requestAnimationFrame(frame); return; }
    if (!gap) watch.add(now - last); else watch.add(Math.max(0, now - last - gap + 16));
    const dt = Math.min(0.05, (now - last) / 1000); last = now;
    if (!still && !frozen) { t += dt; raf = requestAnimationFrame(frame); }
    mx += (tx - mx) * Math.min(1, dt * 3); my += (ty - my) * Math.min(1, dt * 3);
    U.uTime.value = t;
    blob.rotation.set(0.3 + my * 0.35, t * 0.12 + mx * 0.5, 0.1);
    sats.forEach((m) => {
      const d = m.userData, a = t * d.sp + d.ph;
      m.position.set(Math.cos(a) * d.r, Math.sin(a) * d.r * 0.42 + d.tilt, Math.sin(a) * 1.2);
      m.rotation.set(t * 0.4, t * 0.3, 0);
    });
    renderer.render(scene, camera);
  }
  kick();

  return {
    destroy() {
      alive = false; cancelAnimationFrame(raf); io.disconnect(); ro.disconnect();
      window.removeEventListener("pointermove", onMove); document.removeEventListener("visibilitychange", onVis);
      blob.geometry.dispose(); sats.forEach((m) => m.geometry.dispose()); mat.dispose(); smallMat.dispose(); renderer.dispose();
      host.classList.remove("has-gl");
    },
  };
}
