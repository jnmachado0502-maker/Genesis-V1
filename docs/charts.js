// Tiny dependency-free SVG charts with hover tooltips (no CDN needed).
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const el = (tag, attrs = {}, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  function niceTicks(lo, hi, n = 5) {
    if (lo === hi) { lo -= 1; hi += 1; }
    const raw = (hi - lo) / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw);
    const t = [];
    for (let v = Math.floor(lo / step + 1e-9) * step; ; v += step) {
      t.push(+v.toFixed(10));
      if (v >= hi - step * 1e-9) break;   // last tick always covers the max
    }
    return t;
  }
  function frame(host, m) {
    host.innerHTML = "";
    const W = host.clientWidth || 600, H = host.clientHeight || 260;
    const svg = el("svg", {width: W, height: H, viewBox: `0 0 ${W} ${H}`, style: "display:block;overflow:visible"}, host);
    host.parentElement.querySelectorAll(":scope > .tip").forEach(t => t.remove());
    const tip = document.createElement("div"); tip.className = "tip"; host.parentElement.appendChild(tip);
    const show = (html, x, y) => {
      tip.innerHTML = html; tip.style.display = "block";
      const tw = tip.offsetWidth, th = tip.offsetHeight;
      tip.style.left = Math.min(Math.max(x - tw / 2, 0), W - tw) + "px";
      tip.style.top = Math.max(y - th - 12, 0) + "px";
    };
    const hide = () => { tip.style.display = "none"; };
    return {svg, W, H, x0: m.l, x1: W - m.r, y0: m.t, y1: H - m.b, show, hide};
  }
  function yAxis(f, ticks, ys, fmt) {
    ticks.forEach(t => {
      const y = ys(t);
      el("line", {x1: f.x0, x2: f.x1, y1: y, y2: y, stroke: t === 0 ? css("--axis") : css("--grid"), "stroke-width": 1}, f.svg);
      const tx = el("text", {x: f.x0 - 8, y: y + 4, "text-anchor": "end", "font-size": 11.5, fill: css("--ink2"), style: "font-variant-numeric:tabular-nums"}, f.svg);
      tx.textContent = fmt(t);
    });
  }
  function title(f, text) {
    if (!text) return;
    const t = el("text", {x: 0, y: 12, "font-size": 12.5, fill: css("--ink2")}, f.svg); t.textContent = text;
  }

  // vertical bars, diverging color by sign
  function bars(host, {labels, values, title: ttl, fmt = v => v, tip}) {
    const f = frame(host, {l: 46, r: 6, t: 30, b: 24});
    title(f, ttl);
    const ticks = niceTicks(Math.min(0, ...values), Math.max(0, ...values));
    const lo = ticks[0], hi = ticks[ticks.length - 1];
    const ys = v => f.y1 - (v - lo) / (hi - lo) * (f.y1 - f.y0);
    yAxis(f, ticks, ys, fmt);
    const bw = (f.x1 - f.x0) / labels.length, w = Math.min(28, bw - 4);
    labels.forEach((lab, i) => {
      const v = values[i], cx = f.x0 + bw * (i + 0.5), y = ys(Math.max(v, 0)), h = Math.abs(ys(v) - ys(0));
      const r = Math.min(4, h / 2, w / 2);
      const color = v >= 0 ? css("--pos") : css("--neg");
      // rounded data-end, square at the baseline
      const x = cx - w / 2;
      const d = v >= 0
        ? `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`
        : `M${x},${y}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w - r}Q${x + w},${y + h} ${x + w},${y + h - r}V${y}Z`;
      el("path", {d, fill: color}, f.svg);
      if (i % Math.ceil(labels.length / Math.max(2, Math.floor((f.x1 - f.x0) / 42))) === 0) {
        const t = el("text", {x: cx, y: f.y1 + 16, "text-anchor": "middle", "font-size": 11, fill: css("--ink2")}, f.svg);
        t.textContent = lab;
      }
      const hit = el("rect", {x: f.x0 + bw * i, y: f.y0, width: bw, height: f.y1 - f.y0, fill: "transparent"}, f.svg);
      hit.addEventListener("mousemove", () => show(i, cx, Math.min(y, ys(0))));
      hit.addEventListener("touchstart", () => show(i, cx, Math.min(y, ys(0))), {passive: true});
      hit.addEventListener("mouseleave", f.hide);
    });
    function show(i, x, y) { f.show(tip ? tip(i) : `${labels[i]}: ${fmt(values[i])}`, x, y); }
  }

  // horizontal bars with category labels on the left
  function hbars(host, {labels, values, title: ttl, fmt = v => v, tip}) {
    const lw = Math.min(190, (host.clientWidth || 600) * 0.4, Math.max(...labels.map(l => l.length)) * 6.6 + 10);
    const f = frame(host, {l: lw, r: 50, t: 24, b: 20});
    title(f, ttl);
    const ticks = niceTicks(Math.min(0, ...values), Math.max(0, ...values), 4);
    const lo = ticks[0], hi = ticks[ticks.length - 1];
    const xs = v => f.x0 + (v - lo) / (hi - lo) * (f.x1 - f.x0);
    ticks.forEach(t => {
      el("line", {x1: xs(t), x2: xs(t), y1: f.y0, y2: f.y1, stroke: t === 0 ? css("--axis") : css("--grid")}, f.svg);
      const tx = el("text", {x: xs(t), y: f.y1 + 14, "text-anchor": "middle", "font-size": 11, fill: css("--ink2")}, f.svg);
      tx.textContent = fmt(t);
    });
    const bh = (f.y1 - f.y0) / labels.length, h = Math.min(18, bh - 4);
    labels.forEach((lab, i) => {
      const v = values[i], cy = f.y0 + bh * (i + 0.5), x = xs(Math.min(v, 0)), w = Math.abs(xs(v) - xs(0));
      const r = Math.min(4, w / 2, h / 2), y = cy - h / 2;
      const d = v >= 0
        ? `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`
        : `M${x + w},${y}H${x + r}Q${x},${y} ${x},${y + r}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w}Z`;
      el("path", {d, fill: v >= 0 ? css("--pos") : css("--neg")}, f.svg);
      const t = el("text", {x: f.x0 - 8, y: cy + 4, "text-anchor": "end", "font-size": 12, fill: css("--ink")}, f.svg); t.textContent = lab;
      const label = fmt(v), tw = label.length * 6.8;
      const inside = v < 0 && xs(v) - 5 - tw < f.x0;   // no room outside: write it inside the bar end
      const vt = el("text", {x: v >= 0 ? xs(v) + 5 : (inside ? xs(v) + 5 : xs(v) - 5), y: cy + 4,
        "text-anchor": v >= 0 || inside ? "start" : "end", "font-size": 11.5, "font-weight": inside ? 600 : 400,
        fill: inside ? "#ffffff" : css("--ink2")}, f.svg);
      vt.textContent = label;
      const hit = el("rect", {x: 0, y: f.y0 + bh * i, width: f.W, height: bh, fill: "transparent"}, f.svg);
      const s = () => f.show(tip ? tip(i) : `${lab}: ${fmt(v)}`, xs(v), y);
      hit.addEventListener("mousemove", s); hit.addEventListener("touchstart", s, {passive: true});
      hit.addEventListener("mouseleave", f.hide);
    });
  }

  // lines over shared x labels, crosshair + tooltip, legend + direct end labels
  function lines(host, {labels, series, title: ttl, fmt = v => v, xfmt = l => l, maxXTicks = 8, yMin, yMax, legend = true}) {
    const f = frame(host, {l: 46, r: series.length > 1 ? 70 : 10, t: legend && series.length > 1 ? 30 : 24, b: 24});
    title(f, ttl);
    if (legend && series.length > 1) {
      let x = ttl ? 0 : 0;
      series.forEach((s, i) => {
        const g = el("g", {}, f.svg);
        el("rect", {x: x + (ttl ? 0 : 0), y: ttl ? 18 : 2, width: 10, height: 10, rx: 2, fill: s.color}, g);
        const t = el("text", {x: x + 14, y: (ttl ? 18 : 2) + 9.5, "font-size": 12, fill: css("--ink2")}, g); t.textContent = s.name;
        x += 14 + s.name.length * 7 + 16;
      });
      if (ttl) { f.svg.querySelector("text").setAttribute("y", 10); }
    }
    const all = series.flatMap(s => s.values).filter(v => v != null);
    const ticks = niceTicks(yMin ?? Math.min(...all), yMax ?? Math.max(...all));
    const lo = ticks[0], hi = ticks[ticks.length - 1];
    const ys = v => f.y1 - (v - lo) / (hi - lo) * (f.y1 - f.y0);
    const n = labels.length, xs = i => f.x0 + (n === 1 ? 0.5 : i / (n - 1)) * (f.x1 - f.x0);
    yAxis(f, ticks, ys, fmt);
    const every = Math.ceil(n / Math.max(2, Math.min(maxXTicks, Math.floor((f.x1 - f.x0) / 52))));
    labels.forEach((l, i) => {
      if (i % every) return;
      const t = el("text", {x: xs(i), y: f.y1 + 16, "text-anchor": "middle", "font-size": 11, fill: css("--ink2")}, f.svg); t.textContent = xfmt(l);
    });
    const ends = [];
    series.forEach(s => {
      const d = s.values.map((v, i) => `${i ? "L" : "M"}${xs(i).toFixed(1)},${ys(v).toFixed(1)}`).join("");
      el("path", {d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round"}, f.svg);
      if (s.markers) s.values.forEach((v, i) => s.marker === "diamond"
        ? el("rect", {x: xs(i) - 3.5, y: ys(v) - 3.5, width: 7, height: 7, fill: s.color, stroke: css("--surface"), "stroke-width": 2, transform: `rotate(45 ${xs(i)} ${ys(v)})`}, f.svg)
        : el("circle", {cx: xs(i), cy: ys(v), r: 4, fill: s.color, stroke: css("--surface"), "stroke-width": 2}, f.svg));
      if (series.length > 1) ends.push({y: ys(s.values[n - 1]), name: s.name});
    });
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
    ends.forEach(e => { const t = el("text", {x: f.x1 + 6, y: e.y + 4, "font-size": 12, "font-weight": 600, fill: css("--ink")}, f.svg); t.textContent = e.name; });
    const cross = el("line", {y1: f.y0, y2: f.y1, stroke: css("--axis"), "stroke-dasharray": "3 3", visibility: "hidden"}, f.svg);
    const hit = el("rect", {x: f.x0, y: f.y0, width: f.x1 - f.x0, height: f.y1 - f.y0, fill: "transparent"}, f.svg);
    const move = ev => {
      const r = f.svg.getBoundingClientRect(), px = (ev.touches ? ev.touches[0].clientX : ev.clientX) - r.left;
      const i = Math.max(0, Math.min(n - 1, Math.round((px - f.x0) / (f.x1 - f.x0) * (n - 1))));
      cross.setAttribute("x1", xs(i)); cross.setAttribute("x2", xs(i)); cross.setAttribute("visibility", "visible");
      f.show(`<b>${labels[i]}</b><br>` + series.map(s => `<span style="color:${s.color}">■</span> ${s.name}: ${fmt(s.values[i])}`).join("<br>"),
        xs(i), Math.min(...series.map(s => ys(s.values[i]))));
    };
    hit.addEventListener("mousemove", move); hit.addEventListener("touchmove", move, {passive: true}); hit.addEventListener("touchstart", move, {passive: true});
    hit.addEventListener("mouseleave", () => { f.hide(); cross.setAttribute("visibility", "hidden"); });
  }

  // calibration: points joined by lines in a 0..100 square + dashed diagonal
  function calibration(host, {series, xLabel, yLabel}) {
    const f = frame(host, {l: 46, r: 12, t: 30, b: 36});
    let x = 0;
    series.forEach(s => {
      el("rect", {x, y: 2, width: 10, height: 10, rx: 2, fill: s.color}, f.svg);
      const t = el("text", {x: x + 14, y: 11.5, "font-size": 12, fill: css("--ink2")}, f.svg); t.textContent = s.name;
      x += 14 + s.name.length * 7 + 16;
    });
    const ticks = [0, 25, 50, 75, 100];
    const xs = v => f.x0 + v / 100 * (f.x1 - f.x0), ys = v => f.y1 - v / 100 * (f.y1 - f.y0);
    yAxis(f, ticks, ys, v => v + "%");
    ticks.forEach(t => { const tx = el("text", {x: xs(t), y: f.y1 + 15, "text-anchor": "middle", "font-size": 11, fill: css("--ink2")}, f.svg); tx.textContent = t + "%"; });
    const xl = el("text", {x: (f.x0 + f.x1) / 2, y: f.H - 2, "text-anchor": "middle", "font-size": 11.5, fill: css("--ink2")}, f.svg); xl.textContent = xLabel;
    const yl = el("text", {x: 0, y: 0, "text-anchor": "middle", "font-size": 11.5, fill: css("--ink2"), transform: `translate(11 ${(f.y0 + f.y1) / 2}) rotate(-90)`}, f.svg); yl.textContent = yLabel;
    el("line", {x1: xs(0), y1: ys(0), x2: xs(100), y2: ys(100), stroke: css("--ref"), "stroke-dasharray": "4 4"}, f.svg);
    series.forEach(s => {
      el("path", {d: s.pts.map((p, i) => `${i ? "L" : "M"}${xs(p[0])},${ys(p[1])}`).join(""), fill: "none", stroke: s.color, "stroke-width": 2}, f.svg);
      s.pts.forEach(p => {
        const mk = s.marker === "diamond"
          ? el("rect", {x: xs(p[0]) - 4, y: ys(p[1]) - 4, width: 8, height: 8, fill: s.color, stroke: css("--surface"), "stroke-width": 2, transform: `rotate(45 ${xs(p[0])} ${ys(p[1])})`}, f.svg)
          : el("circle", {cx: xs(p[0]), cy: ys(p[1]), r: 4.5, fill: s.color, stroke: css("--surface"), "stroke-width": 2}, f.svg);
        const hit = el("circle", {cx: xs(p[0]), cy: ys(p[1]), r: 12, fill: "transparent"}, f.svg);
        const sh = () => f.show(`${s.name}: said ${p[0].toFixed(0)}%, happened ${p[1].toFixed(0)}%`, xs(p[0]), ys(p[1]));
        hit.addEventListener("mousemove", sh); hit.addEventListener("touchstart", sh, {passive: true}); hit.addEventListener("mouseleave", f.hide);
      });
    });
  }

  window.MiniCharts = {bars, hbars, lines, calibration};
})();
