/* Clubbb portal: light and dark mode, menu, the card conveyor hookup, page transitions,
   and the small helpers used by the forms. */
(function () {
  "use strict";
  var root = document.documentElement;
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var vh = window.innerHeight;
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function cssVar(n) { return getComputedStyle(root).getPropertyValue(n).trim(); }
  // -------------------------------------------------------- light and dark mode
  function setMode(m, save) {
    root.setAttribute("data-mode", m);
    if (save) { try { localStorage.setItem("clubbb-look", m); } catch (e) {} }
    document.querySelectorAll("[data-mode-set]").forEach(function (b) { b.setAttribute("aria-pressed", b.getAttribute("data-mode-set") === m ? "true" : "false"); });
    var meta = document.querySelector('meta[name="theme-color"]'); if (meta) meta.setAttribute("content", cssVar("--bg") || "#000");
  }
  document.querySelectorAll("[data-mode-set]").forEach(function (b) {
    b.addEventListener("click", function () { setMode(b.getAttribute("data-mode-set"), true); });
  });
  // the same site open in two tabs: keep light or dark in step
  window.addEventListener("storage", function (e) { if (e.key === "clubbb-look") setMode(e.newValue === "light" ? "light" : "dark", false); });
  // ------------------------------------------------------------------ menu
  var menuBtn = document.querySelector(".menu-btn"), menu = document.getElementById("menu");
  function setMenu(open) {
    if (!menu) return;
    document.body.classList.toggle("menu-open", open);
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    menuBtn.setAttribute("aria-label", open ? "Close menu" : "Open menu");
    var lab = menuBtn.querySelector(".label"); if (lab) lab.textContent = open ? "Close" : "Menu";
    menu.setAttribute("aria-hidden", open ? "false" : "true");
    if (open) menu.removeAttribute("inert"); else menu.setAttribute("inert", "");
    if (open) {
      var cur = menu.querySelector(".menu-list a");
      setTimeout(function () { cur.focus({ preventScroll: true }); }, 60);
    }
  }
  if (menuBtn && menu) {
    menuBtn.addEventListener("click", function () { setMenu(!document.body.classList.contains("menu-open")); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && document.body.classList.contains("menu-open")) { setMenu(false); menuBtn.focus(); } });
  }

  // -------------------------------------------------------- page transitions
  var intro = document.querySelector("[data-intro]"), spiralSec = document.querySelector("[data-spiral]");
  window.addEventListener("pageshow", function (e) { if (e.persisted) { document.body.classList.remove("leaving"); } });
  requestAnimationFrame(function () { document.body.classList.add("entered"); });
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[data-bloom]");
    if (!a || reduced || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    var href = a.getAttribute("href"); if (!href || href.charAt(0) === "#") return;
    e.preventDefault();
    setMenu(false);
    document.body.classList.add("leaving");
    setTimeout(function () { location.href = href; }, 420);
  });

  // ---------------------------------------------------------- scroll loop
  function scrollState() {
    if (intro) intro.style.setProperty("--fade", clamp((window.scrollY - intro.offsetTop) / (vh * 0.9), 0, 1).toFixed(3));
  }
  var revealEls = document.querySelectorAll("[data-reveal], [data-branch]");
  if (!("IntersectionObserver" in window)) revealEls.forEach(function (el) { el.classList.add("is-in"); });
  else {
    var rio = new IntersectionObserver(function (es) { es.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("is-in"); rio.unobserve(e.target); } }); }, { rootMargin: "0px 0px -12% 0px" });
    revealEls.forEach(function (el) { rio.observe(el); });
  }
  var scrollTick = 0;
  function onScroll() { if (!scrollTick) scrollTick = requestAnimationFrame(function () { scrollTick = 0; scrollState(); }); }
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", function () { vh = window.innerHeight; onScroll(); });
  // ------------------------------------------------- globe and card conveyor
  // three.js is loaded only on pages that have one of them.
  var heroGl = document.querySelector(".neon-hero .nh-gl"), heroHost = heroGl && heroGl.closest(".neon-hero");
  // phones get a still picture of the globe instead (see .nh-still)
  if (heroHost && !window.matchMedia("(max-width: 760px), (pointer: coarse) and (max-height: 500px)").matches) import("/static/neon-hero.js").then(function (m) { m.mount(heroHost, { reduced: reduced }); }).catch(function (e) { console.warn(e); });
  if (spiralSec) import("/static/neon.js").then(function (m) { m.mount(spiralSec, { reduced: reduced }); })
    .catch(function (e) { console.warn(e); spiralSec.classList.add("is-flat"); });
  setMode(root.getAttribute("data-mode") === "light" ? "light" : "dark", false);
  onScroll();


  // ------------------------------------------- dashboard: keep what is typed, so you can jump between parts and come back
  // (runs before the other form code, which reads the fields as it starts)
  (function () {
    var pre = "clubbb-keep-";
    function get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
    function put(k, v) { try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (e) {} }
    function read(f) {
      return JSON.stringify([].filter.call(f.elements, function (e) { return e.name && !/^(file|password|submit|button|hidden)$/.test(e.type); }).map(function (e) {
        return [e.name, e.value, /^(radio|checkbox)$/.test(e.type) ? e.checked : null]; }));
    }
    var sent = get(pre + "sent"), wrong = document.querySelector(".dash .notice.err");
    if (sent) { put(pre + "sent", null); if (!wrong) put(sent, null); }       // it was saved on the site
    document.querySelectorAll("form[data-keep]").forEach(function (f) {
      var key = pre + f.getAttribute("data-keep"), was = read(f), kept = !wrong && get(key);
      if (kept && kept !== was) {
        JSON.parse(kept).forEach(function (x) {
          [].forEach.call(f.elements, function (e) { if (e.name === x[0]) { if (x[2] === null) { if (e.type !== "file") e.value = x[1]; } else if (e.value === x[1]) e.checked = x[2]; } });
        });
        f.querySelectorAll(".su-q[data-empty]").forEach(function (q) { var i = q.querySelector("input"); if (i && i.value) q.removeAttribute("data-empty"); });
        var p = document.createElement("p"); p.className = "kept"; p.setAttribute("role", "status");
        p.innerHTML = 'We kept what you typed. It is not saved yet. <button type="button">Undo it</button>';
        p.querySelector("button").addEventListener("click", function () { put(key, null); location.replace(location.pathname + location.search); });
        f.insertBefore(p, f.firstChild);
      }
      function note() { var now = read(f); put(key, now === was ? null : now); }
      f.addEventListener("input", note); f.addEventListener("change", note);
      f.addEventListener("click", function (e) { if (e.target.closest("button[type=button]")) setTimeout(note, 0); });
      f.addEventListener("submit", function () { put(pre + "sent", key); });
    });
    document.querySelectorAll("form[data-forget]").forEach(function (f) {
      f.addEventListener("submit", function () { try { Object.keys(localStorage).forEach(function (k) { if (k.indexOf(pre) === 0) localStorage.removeItem(k); }); } catch (e) {} });
    });
  })();

  // ------------------------------------------------- clash check while typing
  document.querySelectorAll("form[data-clash-check]").forEach(function (form) {
    var box = form.querySelector(".clash-live"), t = null;
    var token = (/\/manage\/([A-Za-z0-9_-]+)\//.exec(form.getAttribute("action")) || [])[1] || "";
    function esc(v) { return String(v || "").replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
    function when(iso) { var d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); }
    function check() {
      var st = form.elements.starts_at.value; if (!st) { box.innerHTML = ""; return; }
      var q = new URLSearchParams({ starts: st, ends: form.elements.ends_at.value, venue: form.elements.venue.value, token: token, event: form.dataset.event || "" });
      fetch("/api/clashes?" + q).then(function (r) { return r.json(); }).then(function (d) {
        var c = d.clashes || [];
        if (!c.length) { box.innerHTML = '<p class="clash-ok mono">No clashes at that time.</p>'; return; }
        var hard = c.some(function (x) { return x.same_venue; });
        box.innerHTML = '<div class="clash' + (hard ? " is-hard" : "") + '"><p class="mono">' + (hard ? "Venue double-booked" : "Other events at the same time") + "</p><ul>" +
          c.map(function (x) { return '<li class="' + (x.same_venue ? "hard" : "soft") + '"><strong>' + esc(x.title) + "</strong> · " + esc(x.club) + " · " + esc(when(x.starts_at)) + (x.venue ? " · " + esc(x.venue) : "") + (x.same_venue ? " · <em>same venue</em>" : "") + "</li>"; }).join("") + "</ul></div>";
      }).catch(function () {});
    }
    ["starts_at", "ends_at", "venue"].forEach(function (n) { var el = form.elements[n]; if (el) el.addEventListener("input", function () { clearTimeout(t); t = setTimeout(check, 350); }); });
    if (form.elements.starts_at.value) check();
  });

  // ------------------------------------------- on-site reminders ("Starting soon")
  var REM = "clubbb-reminders";
  function loadRem() { try { return JSON.parse(localStorage.getItem(REM) || "[]"); } catch (e) { return []; } }
  function saveRem(list) { try { localStorage.setItem(REM, JSON.stringify(list)); } catch (e) {} }
  // drop anything that ended more than two hours ago
  var rems = loadRem().filter(function (r) { return new Date(r.start).getTime() > Date.now() - 2 * 3600e3; });
  saveRem(rems);
  document.querySelectorAll("[data-remind]").forEach(function (b) {
    var id = b.getAttribute("data-id");
    function paint() { var on = loadRem().some(function (r) { return r.id === id; }); b.textContent = on ? "Reminder saved ✓" : "Remind me on this site"; b.setAttribute("aria-pressed", on ? "true" : "false"); }
    paint();
    b.addEventListener("click", function () {
      var list = loadRem(), on = list.some(function (r) { return r.id === id; });
      if (on) list = list.filter(function (r) { return r.id !== id; });
      else list.push({ id: id, title: b.getAttribute("data-title"), start: b.getAttribute("data-start"), venue: b.getAttribute("data-venue"), url: "/e/" + id });
      saveRem(list); paint();
      if (!on && "Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(function () {});
    });
  });
  // the club may have moved or cancelled something since it was saved here
  if (rems.length) fetch("/api/events?ids=" + rems.map(function (r) { return r.id; }).join(",")).then(function (r) { return r.json(); }).then(function (d) {
    rems.forEach(function (r) { var e = d[r.id]; if (e) { r.title = e.title; r.start = e.start; r.venue = e.venue; r.off = e.off; } });
    saveRem(rems);
  }).catch(function () {}).then(soonToast);
  function soonToast() {
    var now = Date.now(), soon = rems.map(function (r) { return { r: r, t: new Date(r.start).getTime() - now }; })
      .filter(function (x) { return x.t > -3600e3 && x.t < 24 * 3600e3; }).sort(function (a, b) { return a.t - b.t; });
    var seen; try { seen = JSON.parse(sessionStorage.getItem("clubbb-toasted") || "[]"); } catch (e) { seen = []; }
    soon = soon.filter(function (x) { return seen.indexOf(x.r.id) < 0; });
    if (!soon.length) return;
    var x = soon[0], mins = Math.round(x.t / 60000);
    var label = x.r.off ? "Cancelled" : mins <= 0 ? "Happening now" : mins < 60 ? "Starts in " + mins + " min" : "Starts in " + Math.round(mins / 60) + " h";
    var el = document.createElement("div");
    el.className = "toast"; el.setAttribute("role", "status");
    el.innerHTML = '<span class="mono"></span><a></a><button type="button" aria-label="Dismiss">×</button>';
    el.querySelector("span").textContent = label + (soon.length > 1 ? " · +" + (soon.length - 1) + " more" : "");
    var a = el.querySelector("a"); a.textContent = x.r.title; a.href = x.r.url; a.setAttribute("data-bloom", "");
    el.querySelector("button").addEventListener("click", function () { el.classList.remove("in"); setTimeout(function () { el.remove(); }, 400); });
    document.body.appendChild(el);
    setTimeout(function () { el.classList.add("in"); }, 900);
    seen.push(x.r.id); try { sessionStorage.setItem("clubbb-toasted", JSON.stringify(seen)); } catch (e) {}
    if ("Notification" in window && Notification.permission === "granted" && mins <= 60) {
      try { new Notification(x.r.title, { body: label + (x.r.venue ? " · " + x.r.venue : "") }); } catch (e) {}
    }
  }

  // ------------------------------------------- calendar: one busy day open at a time; close it by ×, Escape or tapping elsewhere
  (function () {
    var days = document.querySelectorAll(".cal-busy"); if (!days.length) return;
    function shut(but) { days.forEach(function (d) { if (d !== but && d.open) d.open = false; }); }
    document.addEventListener("click", function (e) {
      var d = e.target.closest(".cal-busy"), x = e.target.closest(".cal-x");
      if (x) { d.open = false; d.querySelector("summary").focus({ preventScroll: true }); return; }
      shut(d);
    });
    document.addEventListener("keydown", function (e) { if (e.key !== "Escape") return; var o = document.querySelector(".cal-busy[open]"); if (o) { o.open = false; o.querySelector("summary").focus({ preventScroll: true }); } });
  })();

  // ------------------------------------------- door list: tick people off without reloading the page
  (function () {
    var door = document.getElementById("door"); if (!door) return;
    var find = document.createElement("label"), word = "", busy = 0;
    find.className = "field door-find"; find.innerHTML = '<span>Find a name</span><input type="search" autocomplete="off">';
    door.parentNode.insertBefore(find, door);
    function sift() { door.querySelectorAll("[data-find]").forEach(function (li) { li.hidden = li.getAttribute("data-find").indexOf(word) < 0; }); }
    find.querySelector("input").addEventListener("input", function () { word = this.value.trim().toLowerCase(); sift(); });
    function load(url, how) {
      busy++;
      return fetch(url, how).then(function (r) { if (!r.ok) throw 0; return r.text(); }).then(function (t) {
        var fresh = new DOMParser().parseFromString(t, "text/html").getElementById("door"); if (!fresh) throw 0;
        if (busy > 1) return;                        // a newer tap is on its way
        var at = document.activeElement && document.activeElement.closest && document.activeElement.closest("#door form");
        var key = at && at.getAttribute("action").replace(/\/(in|out)$/, "");
        door.innerHTML = fresh.innerHTML; sift();
        if (key) { var b = door.querySelector('form[action^="' + key + '/"] button'); if (b) b.focus({ preventScroll: true }); }
      }).finally(function () { busy--; });
    }
    door.addEventListener("submit", function (e) {
      e.preventDefault();
      var f = e.target; f.closest("li").classList.toggle("is-here");
      load(f.action, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: "" }).catch(function () { f.submit(); });
    });
    setInterval(function () { if (!document.hidden && !busy) load(location.pathname).catch(function () {}); }, 15000);
  })();

  // ------------------------------------------------------------ moments
  // photo viewer
  (function () {
    var box = null, list = [], at = 0;
    function show() {
      box.querySelector("img").src = list[at];
      box.querySelector(".lb-count").textContent = list.length > 1 ? (at + 1) + " / " + list.length : "";
    }
    function close() { if (box) { box.classList.remove("in"); setTimeout(function () { if (box) { box.remove(); box = null; } }, 300); } }
    function open(photos) {
      list = photos; at = 0;
      box = document.createElement("div"); box.className = "lightbox"; box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true");
      box.innerHTML = '<img alt=""><button class="lb-x" type="button" aria-label="Close">×</button>' +
        (photos.length > 1 ? '<button class="lb-prev" type="button" aria-label="Previous">‹</button><button class="lb-next" type="button" aria-label="Next">›</button>' : "") +
        '<span class="lb-count mono"></span>';
      document.body.appendChild(box); show();
      requestAnimationFrame(function () { box.classList.add("in"); });
      box.addEventListener("click", function (e) {
        if (e.target.closest(".lb-next")) { at = (at + 1) % list.length; show(); }
        else if (e.target.closest(".lb-prev")) { at = (at - 1 + list.length) % list.length; show(); }
        else if (!e.target.closest("img")) close();
      });
      box.querySelector(".lb-x").focus();
    }
    document.addEventListener("click", function (e) {
      var b = e.target.closest && e.target.closest("[data-gallery]");
      if (!b) return;
      try { open(JSON.parse(b.getAttribute("data-gallery"))); } catch (er) {}
    });
    document.addEventListener("keydown", function (e) {
      if (!box) return;
      if (e.key === "Escape") close();
      if (e.key === "ArrowRight" && list.length > 1) { at = (at + 1) % list.length; show(); }
      if (e.key === "ArrowLeft" && list.length > 1) { at = (at - 1 + list.length) % list.length; show(); }
    });
  })();
  // shrink big photos in the browser before upload (max 1800 px, JPEG)
  document.querySelectorAll("input[type=file][data-shrink]").forEach(function (input) {
    input.addEventListener("change", function () {
      if (!window.DataTransfer || !input.files.length) return;
      var files = Array.prototype.slice.call(input.files, 0, 8), out = new DataTransfer(), left = files.length;
      var note = input.parentNode.querySelector(".shrink-note") || input.parentNode.appendChild(Object.assign(document.createElement("span"), { className: "shrink-note muted small" }));
      note.textContent = "Preparing " + files.length + " photo" + (files.length > 1 ? "s" : "") + "…";
      files.forEach(function (f, i) {
        var done = function (blob) {
          out.items.add(blob ? new File([blob], (f.name.replace(/\.[^.]+$/, "") || "photo") + ".jpg", { type: "image/jpeg" }) : f);
          if (--left === 0) { input.files = out.files; note.textContent = files.length + " photo" + (files.length > 1 ? "s" : "") + " ready"; }
        };
        if (!/^image\//.test(f.type)) return done(null);
        var img = new Image(), url = URL.createObjectURL(f);
        img.onload = function () {
          var k = Math.min(1, 2000 / Math.max(img.width, img.height)), c = document.createElement("canvas");
          c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
          var g = c.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height); URL.revokeObjectURL(url);
          c.toBlob(function (b) { done(b); }, "image/jpeg", 0.85);
        };
        img.onerror = function () { URL.revokeObjectURL(url); done(null); };
        img.src = url;
      });
    });
  });

  // writing a category of your own selects that choice, and choosing it puts you in the box
  document.querySelectorAll(".own-in").forEach(function (inp) {
    var radio = inp.parentNode.querySelector('.own input');
    inp.addEventListener("focus", function () { if (!radio.checked) { radio.checked = true; radio.dispatchEvent(new Event("input", { bubbles: true })); } });
    radio.addEventListener("click", function () { inp.focus(); });
  });
  // buttons that cannot be undone ask first
  document.querySelectorAll("form[data-ask]").forEach(function (f) {
    f.addEventListener("submit", function (e) { if (!window.confirm(f.getAttribute("data-ask"))) e.preventDefault(); });
  });
  // sign-up questions: show the filled ones, and one more each time
  document.querySelectorAll(".su").forEach(function (su) {
    var rows = [].slice.call(su.querySelectorAll(".su-q[data-empty]")), add = su.querySelector(".su-add");
    rows.forEach(function (r) { r.hidden = true; });
    function sync() { add.hidden = !rows.length; }
    add.addEventListener("click", function () { var r = rows.shift(); r.hidden = false; r.querySelector("input").focus(); sync(); });
    sync();
  });
  // colour fields: ready-made swatches next to the custom colour
  document.querySelectorAll('input[type="color"]').forEach(function (inp) {
    var row = document.createElement("span"), list = ["#ff3ea5", "#3cf2a8", "#2f4bff", "#ffe01b", "#ff4a1c", "#8f5bff"];
    row.className = "swatches"; inp.parentNode.insertBefore(row, inp); row.appendChild(inp);
    inp.setAttribute("aria-label", "Any other colour");
    list.slice().reverse().forEach(function (c) {
      var b = document.createElement("button"); b.type = "button"; b.style.background = c; b.setAttribute("aria-label", "Use colour " + c); b._c = c;
      b.addEventListener("click", function (e) { e.preventDefault(); inp.value = c; inp.dispatchEvent(new Event("input", { bubbles: true })); });
      row.insertBefore(b, row.firstChild);
    });
    function mark() { row.querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-pressed", b._c === inp.value ? "true" : "false"); }); }
    inp.addEventListener("input", mark); mark();
  });
  // ------------------------------------- register: a poster that follows the form
  (function () {
    var form = document.querySelector("[data-club-preview]"), box = document.querySelector(".reg-poster");
    if (!form || !box) return;
    var el = function (k) { return box.querySelector('[data-pv="' + k + '"]'); };
    // shown until the club writes its own line
    var LINES = { technical: "It worked on our machine.", cultural: "Too loud for the library.", sports: "We run. Mostly late.",
                  social: "Came for snacks, stayed for the cause.", academic: "We argue for fun.", media: "Shot on no sleep." };
    function draw() {
      var f = form.elements, name = f.name.value.trim() || "Your club", c = f.accent.value || "#ff3ea5";
      el("name").textContent = name;
      var own = f.category.value === "+own", cat = own ? f.category_own.value.trim() || "your own" : f.category.value;
      var line = LINES[cat] || "There was no box for us.";
      f.tagline.placeholder = line;
      el("tagline").textContent = f.tagline.value.trim() || line;
      el("category").textContent = own ? cat.toLowerCase() : cat;
      var mark = Array.from(name)[0].toUpperCase();
      box.querySelectorAll(".rp-mark i").forEach(function (i) { i.textContent = mark; });
      var word = name.split(/\s+/).reduce(function (m, w) { return Math.max(m, w.length); }, 1);
      box.style.setProperty("--len", Math.max(word, 6));
      box.style.setProperty("--pc", c);
      var n = parseInt(c.slice(1), 16), lum = (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
      box.style.setProperty("--pi", lum > 0.42 ? "#0b0b0c" : "#f7f7f2");
    }
    form.addEventListener("input", draw); draw();
    // a poster of their own takes the place of the drawn one
    var pic = null, note = document.querySelector(".rp-note"), drawn = note && note.textContent;
    form.elements.poster.addEventListener("change", function () {
      var f = this.files[0];
      if (pic) { URL.revokeObjectURL(pic.src); pic.remove(); pic = null; }
      if (f && /^image\//.test(f.type)) { pic = new Image(); pic.className = "own-poster"; pic.alt = ""; pic.src = URL.createObjectURL(f); box.parentNode.appendChild(pic); }
      box.style.display = pic ? "none" : "";
      if (note) note.textContent = pic ? "Your own poster" : drawn;
    });
    if (reduced) return;
    // the poster glitches for a moment when something big changes
    var tilt = box.parentNode, busy = 0;
    function glitch() {
      if (busy) return; busy = 1;
      var bits = [[8, 74, -16], [30, 58, 22], [47, 40, -30], [66, 20, 14], [84, 6, -20]].map(function (b) {
        var c = box.cloneNode(true); c.className += " rp-slice";
        c.style.clipPath = "inset(" + b[0] + "% -10% " + b[1] + "% -10%)"; c.style.setProperty("--sx", b[2] + "px");
        tilt.appendChild(c); return c;
      });
      setTimeout(function () { bits.forEach(function (c) { c.remove(); }); busy = 0; }, 420);
    }
    form.addEventListener("change", function (e) { if (/^(name|category|category_own|tagline)$/.test(e.target.name)) glitch(); });
    form.addEventListener("click", function (e) { if (e.target.closest(".swatches button")) glitch(); });
    // and leans toward the pointer
    var sheet = form.closest(".reg");
    sheet.addEventListener("pointermove", function (e) {
      if (e.pointerType === "touch") return;
      var r = tilt.getBoundingClientRect();
      tilt.style.setProperty("--ry", clamp((e.clientX - r.left - r.width / 2) / innerWidth, -.6, .6) * 26 + "deg");
      tilt.style.setProperty("--rx", clamp((e.clientY - r.top - r.height / 2) / innerHeight, -.6, .6) * -18 + "deg");
    });
    sheet.addEventListener("pointerleave", function () { tilt.style.setProperty("--ry", "0deg"); tilt.style.setProperty("--rx", "0deg"); });
  })();

  // ------------------------------------------------------------ small bits
  // arriving from Club registrations: open the application form
  (function () {
    var j = location.hash === "#join" && document.getElementById("join");
    if (j && j.tagName === "DETAILS") { j.open = true; setTimeout(function () { j.scrollIntoView({ block: "start" }); }, 400); }
  })();
  // pictures that load late push the page down: go back to the part we were sent to, unless the visitor has moved
  (function () {
    var t = location.hash.length > 1 && document.getElementById(location.hash.slice(1)), moved = false;
    if (!t) return;
    ["wheel", "touchstart", "keydown", "pointerdown"].forEach(function (n) { window.addEventListener(n, function () { moved = true; }, { once: true, passive: true }); });
    var aim = function () { if (!moved) t.scrollIntoView({ block: "start", behavior: "instant" }); };
    window.addEventListener("load", aim);
    if (window.ResizeObserver) { var ro = new ResizeObserver(aim); ro.observe(document.body); setTimeout(function () { ro.disconnect(); }, 4000); }
  })();
  document.querySelectorAll("[data-copy]").forEach(function (b) {
    b.addEventListener("click", function () {
      var text = b.getAttribute("data-copy"), old = b.textContent;
      var done = function () { b.textContent = "Copied"; setTimeout(function () { b.textContent = old; }, 1500); };
      if (navigator.clipboard) navigator.clipboard.writeText(location.origin + text).then(done).catch(function () {});
    });
  });
})();
