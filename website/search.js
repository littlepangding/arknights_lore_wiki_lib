(() => {
  const q = document.getElementById("q"), box = document.getElementById("hits"), up = document.body.dataset.up;
  let data, on = -1, turn = 0;
  const norm = s => s.toLowerCase().replace(/[\s·・•.\-'’“”"]/g, "");
  const load = () => data ||= fetch(up + "search.json").then(r => { if (!r.ok) throw 0; return r.json(); })
    .then(d => d.map(([t, u, k, a]) => ({ t, u, k, a, n: norm(t), an: a.map(norm) }))).catch(() => { data = null; throw 0; });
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
      a.href = up + e.u + ".html"; a.textContent = e.t; sm.textContent = (e.k ? "剧情" : "角色") + (sc[1] ? "，又名 " + sc[1] : ""); a.append(sm); li.append(a); return li;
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
