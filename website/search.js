(() => {
  const q = document.getElementById("q"), box = document.getElementById("hits"), up = document.body.dataset.up;
  let data, on = -1, turn = 0;
  const norm = s => s.toLowerCase().replace(/[\s·・•.\-'’“”"]/g, "");
  const load = () => data ||= fetch(up + "search.json?v=" + document.body.dataset.v).then(r => { if (!r.ok) throw 0; return r.json(); })
    .then(d => d.map(([t, u, k, a, f]) => ({ t, u, k, a, f, n: norm(t), an: a.map(norm) }))).catch(() => { data = null; throw 0; });
  const score = (e, s) => {
    if (e.n === s) return [0]; const i = e.an.indexOf(s); if (i >= 0) return [1, e.a[i]];
    if (e.n.startsWith(s)) return [2]; if (e.n.includes(s)) return [3];
    const j = e.an.findIndex(a => a.includes(s)); return j >= 0 ? [4, e.a[j]] : null;
  };
  const note = m => { box.replaceChildren(Object.assign(document.createElement("p"), { textContent: m })); box.hidden = false; };
  async function run() {
    const s = norm(q.value), me = ++turn; on = -1; if (!s) { box.hidden = true; return; }
    let d; try { d = await load(); } catch { if (me === turn) note("搜索数据没有载入，请重试。"); return; }
    if (me !== turn) return;
    const r = d.map(e => [score(e, s), e]).filter(x => x[0]).sort((a, b) => a[0][0] - b[0][0]).slice(0, 12);
    if (!r.length) return note("没有找到相关的角色或剧情。");
    box.replaceChildren(...r.map(([sc, e]) => {
      const li = document.createElement("li"), a = document.createElement("a"), sm = document.createElement("small");
      a.href = up + e.u + document.body.dataset.ext; a.textContent = e.t; sm.textContent = (e.k ? "剧情" : "角色") + (sc[1] ? "，又名 " + sc[1] : ""); a.append(sm);
      if (e.f) a.prepend(Object.assign(document.createElement("img"), { src: up + "avatar/" + e.u.split("/")[1] + ".webp", alt: "", className: "face" }));
      li.append(a); return li;
    })); box.hidden = false;
  }
  q.addEventListener("focus", () => { load().catch(() => {}); if (q.value) run(); }); q.addEventListener("input", run);
  q.addEventListener("keydown", e => {
    const as = [...box.querySelectorAll("a")];
    if (e.key === "Escape") { box.hidden = true; return; }
    if (e.key === "Enter" && !e.isComposing) { (as[on] || as[0])?.click(); return; }
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && as.length && !e.isComposing) {
      e.preventDefault(); on = (on + (e.key === "ArrowDown" ? 1 : -1) + as.length) % as.length;
      as.forEach((a, i) => a.classList.toggle("on", i === on)); as[on].scrollIntoView({ block: "nearest" });
    }
  });
  document.addEventListener("click", e => { if (!e.target.closest(".find")) box.hidden = true; });
})();

// class filter on the character index
(() => {
  const bar = document.querySelector(".pick"); if (!bar) return;
  bar.hidden = false;
  const tiles = [...bar.parentElement.querySelectorAll("li[data-class]")], btns = [...bar.querySelectorAll("button")];
  bar.addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return;
    const on = b.getAttribute("aria-pressed") !== "true";
    btns.forEach(x => x.setAttribute("aria-pressed", String(on && x === b)));
    tiles.forEach(t => { t.hidden = on && t.dataset.class !== b.dataset.class; });
  });
  // char_index.html#class-medic (the front page's side bar) opens with that class picked
  const pick = () => {
    const b = bar.querySelector(`button[data-class="${CSS.escape(location.hash.replace("#class-", ""))}"]`);
    if (!b) return;
    if (b.getAttribute("aria-pressed") !== "true") b.click();
    bar.parentElement.scrollIntoView();
  };
  addEventListener("hashchange", pick); pick();
})();
// front page: mark the section in view in the side bar
(() => {
  const links = [...document.querySelectorAll(".spy a")]; if (!links.length) return;
  const secs = links.map(a => document.getElementById(a.hash.slice(1)));
  const mark = () => {
    let at = secs.findLastIndex(s => s.getBoundingClientRect().top < innerHeight * .35);
    if (scrollY + innerHeight >= document.documentElement.scrollHeight - 4) at = secs.length - 1;
    links.forEach((a, i) => i === at ? a.setAttribute("aria-current", "true") : a.removeAttribute("aria-current"));
  };
  addEventListener("scroll", mark, { passive: true }); addEventListener("resize", mark); mark();
})();
// hover card on links to a character or a story (mouse or keyboard; touch goes straight to the page)
(() => {
  const up = document.body.dataset.up, can = matchMedia("(hover: hover) and (pointer: fine)");
  let data, box, now, timer;
  const load = () => data ||= fetch(up + "cards.json?v=" + document.body.dataset.v).then(r => { if (!r.ok) throw 0; return r.json(); }).catch(() => { data = null; return {}; });
  const el = (tag, cls, text) => { const x = document.createElement(tag); if (cls) x.className = cls; if (text) x.textContent = text; return x; };
  const pic = (src, cls) => { const x = el("img", cls); x.src = up + src; x.alt = ""; return x; };
  const key = a => { const m = /(?:^|\/)(char_v3|stories)\/([^\/?#]+)(?:\.html)?$/.exec(decodeURI(a.pathname)); return m && m[1] + "/" + m[2]; };
  const hide = () => { clearTimeout(timer); if (box) box.hidden = true; now?.removeAttribute("aria-describedby"); now = null; };
  function fill(c, k) {
    box.replaceChildren(); box.className = "card" + (c.e ? " wide-art" : "");
    const head = el("div", "head"), id = k.split("/")[1], t = el("div");
    if (c.f) head.append(pic("avatar/" + id + ".webp", "face"));
    if (c.e) box.append(pic("event/" + id + ".webp", "ev"));
    if (c.l) { const l = el("small", "", c.l); l.lang = "en"; t.append(l); }
    t.append(el("b", "", c.n));
    const f = el("p", "facts");
    if (c.c) { const j = el("span", "job"); j.append(pic("class/" + c.c + ".webp"), c.cn); f.append(j, el("span", "stars", "★".repeat(c.s))); if (c.g) f.append(el("span", "", c.g)); }
    if (c.k) f.append(el("span", "", c.k)); if (c.d) f.append(el("span", "", c.d));
    if (f.childNodes.length) t.append(f);
    head.append(t); const body = el("div", "in"); body.append(head, el("p", "", c.t));
    if (c.w) { const w = el("div", "who"); w.append(...c.w.map(i => pic("avatar/" + i + ".webp", "face"))); body.append(w); }
    box.append(body);
  }
  async function show(a) {
    const k = key(a), c = (await load())[k]; if (now !== a) return; if (!c) { now = null; return; }
    if (!box) { box = el("div"); box.id = "card"; box.setAttribute("role", "tooltip"); document.body.append(box); }
    fill(c, k); box.hidden = false; a.setAttribute("aria-describedby", "card");
    const r = a.getClientRects()[0] || a.getBoundingClientRect(), w = box.offsetWidth, h = box.offsetHeight, gap = 10;
    box.style.left = Math.max(12, Math.min(r.left, innerWidth - w - 12)) + "px";
    box.style.top = (r.bottom + gap + h < innerHeight || r.top - gap - h < 60 ? Math.min(r.bottom + gap, Math.max(60, innerHeight - h - 8)) : r.top - gap - h) + "px";
  }
  const want = (a, wait) => { if (a === now) return; hide(); if (!key(a) || a.pathname === location.pathname) return; now = a; load(); timer = setTimeout(show, wait, a); };
  const link = e => e.target.closest?.("main a[href]");
  document.addEventListener("pointerover", e => { if (e.pointerType !== "mouse" || !can.matches) return; const a = link(e); if (a) want(a, 220); else if (now) hide(); });
  document.addEventListener("pointermove", e => { if (now || e.pointerType !== "mouse" || !can.matches) return; const a = link(e); if (a) want(a, 220); }, { passive: true });
  document.addEventListener("focusin", e => { const a = link(e); if (a && a.matches(":focus-visible")) want(a, 220); else hide(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") hide(); });
  addEventListener("scroll", hide, { passive: true }); document.addEventListener("pointerdown", hide); document.documentElement.addEventListener("pointerleave", hide);
})();
