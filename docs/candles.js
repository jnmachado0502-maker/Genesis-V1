// Dependency-free SVG candlestick chart: price + volume panes, crosshair with OHLC
// readout, wheel/pinch zoom, drag pan, live last-price tag, target line, signal markers.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const el = (tag, a, p) => { const e = document.createElementNS(NS, tag); for (const k in a) e.setAttribute(k, a[k]); if (p) p.appendChild(e); return e; };
  const pxDp = v => (Math.abs(v) >= 10 ? 2 : Math.abs(v) >= 1 ? 3 : Math.abs(v) >= 0.01 ? 5 : 7);   // BTC keeps 2 decimals; cheap coins get more
  const fmtPx = v => v.toLocaleString("en-US", {minimumFractionDigits: pxDp(v), maximumFractionDigits: pxDp(v)});
  const fmtVol = v => v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
  function niceStep(range, n) { const raw = range / n, mag = Math.pow(10, Math.floor(Math.log10(raw))); return [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw); }
  const timeLbl = (t, sec, tf) => { const d = new Date(t);
    if (tf >= 1440) return d.toLocaleDateString([], {month: "short", day: "numeric"});
    if (tf >= 60) return d.toLocaleDateString([], {month: "numeric", day: "numeric"}) + " " + d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    return d.toLocaleTimeString([], sec ? {hour: "2-digit", minute: "2-digit", second: "2-digit"} : {hour: "2-digit", minute: "2-digit"}); };

  class CandleChart {
    constructor(host, {onHover, drawKey = "genesis-drawings"} = {}) {
      this.host = host; this.onHover = onHover; this.drawKey = drawKey;
      this.style = "candles"; this.log = false;   // opt-in extras (trading desk): style, log scale, more overlays
      this.raw = []; this.tf = 1; this.count = 120; this.offset = 0; // offset = bars hidden on the right
      this.markers = []; this.strike = null; this.win = null; this.hoverI = null;
      this.show = {trend: false, ema: true, levels: true, rejections: true, slope: true, rsi: true};
      this.mode = null; this.pending = null; this.sel = null; this.drag = null; this.onDraw = null;
      try { this.drawings = JSON.parse(localStorage.getItem(this.drawKey) || "[]"); } catch (e) { this.drawings = []; }
      window.addEventListener("keydown", e => { if ((e.key === "Delete" || e.key === "Backspace") && this.sel && document.activeElement === document.body) { this.remove(this.sel); e.preventDefault(); } });
      host.addEventListener("wheel", e => { e.preventDefault(); this.zoom(e.deltaY > 0 ? 1.15 : 1 / 1.15); }, {passive: false});
      let drag = null, pinch = null;
      host.addEventListener("pointerdown", e => {
        const r = host.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
        host.setPointerCapture(e.pointerId);
        if (this.mode && this._m) {
          const pt = {t: this.xToT(x), p: this.yToP(y)};
          if (this.mode === "h") { this.add({type: "h", p: pt.p}); this.setMode(null); }
          else if (!this.pending) { this.pending = pt; }
          else { this.add({type: "t", t1: this.pending.t, p1: this.pending.p, t2: pt.t, p2: pt.p}); this.pending = null; this.setMode(null); }
          this.render(); return;
        }
        const hit = this.hitTest(x, y);
        if (hit) { this.sel = hit.d.id; this.drag = {...hit, x, y, orig: JSON.parse(JSON.stringify(hit.d))}; this.render(); return; }
        this.sel = null;
        drag = {x: e.clientX, off: this.offset};
      });
      host.addEventListener("pointerup", () => { if (this.drag) { this.save(); this.drag = null; } drag = null; });
      host.addEventListener("pointercancel", () => { this.drag = null; drag = null; });
      host.addEventListener("pointermove", e => {
        const r = host.getBoundingClientRect();
        if (this.drag && this._m) {  // move (offset) a drawing or one of its ends
          const g = this.drag, d = this.drawings.find(z => z.id === g.d.id), x = e.clientX - r.left, y = e.clientY - r.top;
          const dp = this.yToP(y) - this.yToP(g.y), dt = this.xToT(x) - this.xToT(g.x), o = g.orig;
          if (d.type === "h") d.p = o.p + dp;
          else if (g.part === "p1") { d.t1 = o.t1 + dt; d.p1 = o.p1 + dp; }
          else if (g.part === "p2") { d.t2 = o.t2 + dt; d.p2 = o.p2 + dp; }
          else { d.t1 = o.t1 + dt; d.t2 = o.t2 + dt; d.p1 = o.p1 + dp; d.p2 = o.p2 + dp; }
          this.hoverX = x; this.hoverY = y; this.render(); return;
        }
        if (drag && !pinch) {
          const bw = this.plotW / this.count, d = Math.round((e.clientX - drag.x) / bw);
          this.offset = Math.max(0, Math.min(this.bars.length - 10, drag.off + d));
        }
        this.hoverX = e.clientX - r.left; this.hoverY = e.clientY - r.top; this.render();
      });
      host.addEventListener("pointerleave", () => { this.hoverX = null; this.render(); });
      host.addEventListener("dblclick", () => { this.offset = 0; this.render(); });
      host.addEventListener("touchstart", e => { if (e.touches.length === 2) pinch = {d: dist(e.touches), c: this.count}; }, {passive: true});
      host.addEventListener("touchmove", e => { if (pinch && e.touches.length === 2) { this.count = clamp(Math.round(pinch.c * pinch.d / dist(e.touches)), 20, 600); this.render(); } }, {passive: true});
      host.addEventListener("touchend", () => { pinch = null; }, {passive: true});
      const dist = t => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
      const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
      new ResizeObserver(() => this.render()).observe(host);
    }
    setMode(m) { this.mode = m; this.pending = null; this.host.style.cursor = m ? "crosshair" : ""; if (this.onMode) this.onMode(m); }
    add(d) { d.id = Date.now().toString(36) + Math.random().toString(36).slice(2, 6); this.drawings.push(d); this.sel = d.id; this.save(); }
    remove(id) { this.drawings = this.drawings.filter(d => d.id !== id); if (this.sel === id) this.sel = null; this.save(); this.render(); }
    setDrawKey(k) { this.drawKey = k; this.sel = null; this.pending = null; try { this.drawings = JSON.parse(localStorage.getItem(k) || "[]"); } catch (e) { this.drawings = []; } this.render(); }
    setStyle(st) { this.style = st; this.render(); }
    setLog(on) { this.log = !!on; this.render(); }
    clearDrawings() { this.drawings = []; this.sel = null; this.save(); this.render(); }
    save() { try { localStorage.setItem(this.drawKey, JSON.stringify(this.drawings)); } catch (e) { /* storage unavailable */ } if (this.onDraw) this.onDraw(this.drawings); }
    xToT(x) { const m = this._m; return m.t0 + (x - m.x0) / m.bw * m.tfms; }
    tToX(t) { const m = this._m; return m.x0 + (t - m.t0) / m.tfms * m.bw; }
    yToP(y) { const m = this._m, f = m.log ? Math.log : (v => v), u = f(m.hi) - (y - m.top) / (m.priceB - m.top) * (f(m.hi) - f(m.lo)); return m.log ? Math.exp(u) : u; }
    pToY(p) { const m = this._m, f = m.log ? Math.log : (v => v); return m.top + (f(m.hi) - f(p)) / (f(m.hi) - f(m.lo)) * (m.priceB - m.top); }
    hitTest(x, y) {
      if (!this._m) return null;
      for (const d of this.drawings.slice().reverse()) {
        if (d.type === "h") { if (Math.abs(this.pToY(d.p) - y) < 7 && x < this._m.plotW) return {d, part: "line"}; continue; }
        const x1 = this.tToX(d.t1), y1 = this.pToY(d.p1), x2 = this.tToX(d.t2), y2 = this.pToY(d.p2);
        if (Math.hypot(x - x1, y - y1) < 9) return {d, part: "p1"};
        if (Math.hypot(x - x2, y - y2) < 9) return {d, part: "p2"};
        const L2 = (x2 - x1) ** 2 + (y2 - y1) ** 2, u = L2 ? Math.max(0, Math.min(1, ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / L2)) : 0;
        if (Math.hypot(x - (x1 + u * (x2 - x1)), y - (y1 + u * (y2 - y1))) < 7) return {d, part: "line"};
      }
      return null;
    }
    zoom(f) { this.count = Math.max(20, Math.min(600, Math.round(this.count * f))); this.render(); }
    setCount(n) { this.count = n; this.offset = 0; this.render(); }
    setTf(tf) { this.tf = tf; this.offset = 0; this.aggregate(); this.render(); }
    toggle(name, on) { this.show[name] = on; this.render(); }
    setBars(raw) { this.raw = raw; this.aggregate(); this.render(); }
    setStrike(level, winStart, winEnd) { this.strike = level; this.win = winStart ? [winStart, winEnd] : null; }
    setMarkers(m) { this.markers = m; }
    aggregate() {
      const tf = this.tf * 60000, out = [];
      for (const b of this.raw) {
        const t = Math.floor(b.t / tf) * tf, last = out[out.length - 1];
        if (last && last.t === t) { last.h = Math.max(last.h, b.h); last.l = Math.min(last.l, b.l); last.c = b.c; last.v += b.v; }
        else out.push({t, o: b.o, h: b.h, l: b.l, c: b.c, v: b.v});
      }
      this.bars = out;
      this.overlays();
    }
    overlays() {
      const B = this.bars, n = B.length, sec = this.tf < 1;
      const L1 = sec ? 60 : Math.max(2, Math.round(60 / this.tf)), L4 = sec ? 300 : Math.max(4, Math.round(240 / this.tf));
      const span = m => (m >= 1440 ? Math.round(m / 1440) + "d" : m >= 60 ? Math.round(m / 60) + "h" : m + "m");
      this.lvlNames = sec ? ["1m", "5m"] : [span(L1 * this.tf), span(L4 * this.tf)];
      const a = 2 / (20 + 1); let e = null, num = 0, den = 0;
      for (let i = 0; i < n; i++) { num = B[i].c + (1 - a) * num; den = 1 + (1 - a) * den; B[i].ema = num / den; }
      for (const [key, L] of [["e9", 9], ["e21", 21]]) {   // EMA 9 / 21 (standard recursive, seeded at the first close)
        const k = 2 / (L + 1); let v = null;
        for (let i = 0; i < n; i++) { v = v == null ? B[i].c : B[i].c * k + v * (1 - k); B[i][key] = v; }
      }
      { let ag = 0, al = 0;                                   // RSI 14 (Wilder)
        for (let i = 0; i < n; i++) {
          if (!i) { B[i].rsi = null; continue; }
          const d = B[i].c - B[i - 1].c, g = Math.max(d, 0), l = Math.max(-d, 0);
          if (i <= 14) { ag += g / 14; al += l / 14; B[i].rsi = i < 14 ? null : (al ? 100 - 100 / (1 + ag / al) : 100); }
          else { ag = (ag * 13 + g) / 14; al = (al * 13 + l) / 14; B[i].rsi = al ? 100 - 100 / (1 + ag / al) : 100; }
        }
      }
      { let pv = 0, vv = 0, day = null, s20 = 0, q20 = 0, s50 = 0, s200 = 0;   // VWAP (UTC session), Bollinger 20/2, SMA 50/200, Heikin-Ashi
        for (let i = 0; i < n; i++) {
          const b = B[i], d = Math.floor(b.t / 86400000);
          if (d !== day) { pv = 0; vv = 0; day = d; }
          const tp = (b.h + b.l + b.c) / 3; pv += tp * b.v; vv += b.v; b.vwap = vv > 0 ? pv / vv : null;
          s20 += b.c; q20 += b.c * b.c; s50 += b.c; s200 += b.c;
          if (i >= 20) { s20 -= B[i - 20].c; q20 -= B[i - 20].c ** 2; }
          if (i >= 50) s50 -= B[i - 50].c;
          if (i >= 200) s200 -= B[i - 200].c;
          if (i >= 19) { const m = s20 / 20, sd = Math.sqrt(Math.max(0, q20 / 20 - m * m)); b.bbm = m; b.bbu = m + 2 * sd; b.bbl = m - 2 * sd; } else b.bbm = b.bbu = b.bbl = null;
          b.sma50 = i >= 49 ? s50 / 50 : null; b.sma200 = i >= 199 ? s200 / 200 : null;
          b.hc = (b.o + b.h + b.l + b.c) / 4; b.ho = i ? (B[i - 1].ho + B[i - 1].hc) / 2 : (b.o + b.c) / 2;
          b.hh = Math.max(b.h, b.ho, b.hc); b.hl = Math.min(b.l, b.ho, b.hc);
        }
      }
      if (sec) for (let i = 0; i < n; i++) {                   // 1s view: rolling 60-second average (what Kalshi settles on)
        let sum = 0, cnt = 0; for (let j = Math.max(0, i - 59); j <= i; j++) { sum += B[j].c; cnt++; } B[i].a60 = i >= 59 ? sum / cnt : null;
      }
      for (let i = 0; i < n; i++) {
        const b = B[i];
        const lvl = (L) => { if (i < L) return [null, null]; let hi = -Infinity, lo = Infinity; for (let j = i - L; j < i; j++) { hi = Math.max(hi, B[j].h); lo = Math.min(lo, B[j].l); } return [hi, lo]; };
        [b.ceil1, b.floor1] = lvl(L1); [b.ceil4, b.floor4] = lvl(L4);
        b.rejUp = b.ceil1 != null && b.h > b.ceil1 && b.c < b.ceil1;     // poked above the ceiling, closed back below
        b.rejDn = b.floor1 != null && b.l < b.floor1 && b.c > b.floor1;  // poked below the floor, closed back above
        b.fbUp = false; b.fbDn = false;
        for (let j = Math.max(0, i - 3); j < i; j++) {
          if (B[j].ceil1 != null && B[j].c > B[j].ceil1 && b.c < B[j].ceil1) b.fbUp = true;   // broke out, then fell back
          if (B[j].floor1 != null && B[j].c < B[j].floor1 && b.c > B[j].floor1) b.fbDn = true;
        }
        const k = 3, prev = i >= k ? B[i - k].ema : null;
        b.slopeRaw = prev ? (b.ema - prev) / (k * this.tf) : 0;                    // $ per minute
        b.slope = i ? 0.35 * b.slopeRaw + 0.65 * B[i - 1].slope : 0;                // smoothed
      }
    }
    render() {
      const host = this.host, W = host.clientWidth, H = host.clientHeight;
      if (!W || !H || !this.bars || !this.bars.length) return;
      const axR = 70, axB = 22, top = 8, rsiH = this.show.rsi ? Math.round((H - axB - top) * 0.14) : 0, slopeH = this.show.slope ? Math.round((H - axB - top) * 0.15) : 0;
      const paneH = slopeH + rsiH + (slopeH ? 8 : 0) + (rsiH ? 8 : 0);
      const volH = this.show.vol === false ? 0 : Math.round((H - axB - top) * 0.11), priceB = H - axB - volH - paneH - 6;
      const volBottom = H - axB - paneH;
      const plotW = W - axR; this.plotW = plotW;
      const n = this.bars.length, end = n - this.offset, start = Math.max(0, end - this.count);
      const vis = this.bars.slice(start, end), bw = plotW / this.count;
      let lo = Math.min(...vis.map(b => b.l)), hi = Math.max(...vis.map(b => b.h));
      const sec = this.tf < 1, lastVis = vis[vis.length - 1];
      if (!sec) {  // minute views: keep the target and the levels on screen
        if (this.strike && this.offset < 5) { lo = Math.min(lo, this.strike); hi = Math.max(hi, this.strike); }
        if (this.show.levels && lastVis && lastVis.ceil1 != null) { hi = Math.max(hi, lastVis.ceil1); lo = Math.min(lo, lastVis.floor1); }
      } else if (hi - lo < 4) { const mid = (hi + lo) / 2; hi = mid + 2; lo = mid - 2; }  // 1s: fit the candles, at least $4 tall
      if (this.show.bb) for (const b of vis) if (b.bbu != null) { hi = Math.max(hi, b.bbu); lo = Math.min(lo, b.bbl); }
      const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
      const logY = this.log && lo > 0, fy = logY ? Math.log : (v => v), fhi = fy(hi), flo = fy(lo);
      const ys = v => top + (fhi - fy(v)) / (fhi - flo) * (priceB - top);
      const xi = i => (i - start + 0.5) * bw + (this.count - (end - start)) * bw; // right-aligned
      const vmax = Math.max(...vis.map(b => b.v)) || 1, vy0 = volBottom;
      const up = css("--up"), dn = css("--down"), grid = css("--grid"), ink2 = css("--ink2"), surf = css("--surface");
      host.innerHTML = "";
      const svg = el("svg", {width: W, height: H}, host);
      // grid + price axis
      const step = niceStep(hi - lo, Math.max(3, Math.floor((priceB - top) / 55)));
      for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) {
        const y = ys(v);
        el("line", {x1: 0, x2: plotW, y1: y, y2: y, stroke: grid}, svg);
        const t = el("text", {x: plotW + 8, y: y + 4, "font-size": 11, fill: ink2, "font-variant-numeric": "tabular-nums"}, svg); t.textContent = fmtPx(v);
      }
      // time axis + window boundaries
      const every = Math.max(1, Math.ceil((this.tf < 1 ? 95 : 80) / bw));
      vis.forEach((b, j) => {
        const i = start + j, x = xi(i);
        if (i % every === 0) {
          el("line", {x1: x, x2: x, y1: top, y2: H - axB, stroke: grid}, svg);
          const t = el("text", {x, y: H - 6, "text-anchor": "middle", "font-size": 11, fill: ink2}, svg); t.textContent = timeLbl(b.t, this.tf < 1, this.tf);
        }
      });
      el("line", {x1: plotW, x2: plotW, y1: 0, y2: H - axB, stroke: css("--axis")}, svg);
      if (slopeH) el("line", {x1: 0, x2: plotW, y1: volBottom + 4, y2: volBottom + 4, stroke: grid}, svg);
      el("line", {x1: 0, x2: plotW, y1: priceB + 3, y2: priceB + 3, stroke: grid}, svg);
      // current window shading
      if (this.win) {
        const tf = this.tf * 60000, i0 = this.bars.findIndex(b => b.t >= Math.floor(this.win[0] / tf) * tf);
        if (i0 >= start) {
          const x0 = xi(i0) - bw / 2, x1 = Math.min(plotW, x0 + (this.win[1] - this.win[0]) / tf * bw);
          el("rect", {x: x0, y: top, width: Math.max(0, x1 - x0), height: priceB - top, fill: css("--accent"), opacity: 0.06}, svg);
        }
      }
      // candles + volume (up = hollow, down = filled: shape encodes direction too)
      const cw = Math.max(1, Math.min(14, bw * 0.7));
      const style = this.style || "candles";
      if (style === "line" || style === "area") {
        let d = ""; vis.forEach((b, j) => { d += (d ? "L" : "M") + xi(start + j).toFixed(1) + "," + ys(b.c).toFixed(1); });
        const col = css("--accent");
        if (style === "area") el("path", {d: d + `L${xi(end - 1)},${priceB}L${xi(start)},${priceB}Z`, fill: col, opacity: 0.12}, svg);
        el("path", {d, fill: "none", stroke: col, "stroke-width": 2, "stroke-linejoin": "round"}, svg);
      }
      vis.forEach((b0, j) => {
        const ha = style === "heikin", b = ha ? {o: b0.ho, h: b0.hh, l: b0.hl, c: b0.hc, v: b0.v} : b0;
        const i = start + j, x = xi(i), isUp = b.c >= b.o, col = isUp ? up : dn;
        const vol = () => { if (volH) { const vh = b.v / vmax * (volH - 2); el("rect", {x: x - cw / 2, y: vy0 - vh, width: cw, height: vh, fill: col, opacity: 0.35}, svg); } };
        if (style === "line" || style === "area") { vol(); return; }
        if (style === "ohlc") {
          el("line", {x1: x, x2: x, y1: ys(b.h), y2: ys(b.l), stroke: col, "stroke-width": 1.4}, svg);
          el("line", {x1: x - cw / 2, x2: x, y1: ys(b.o), y2: ys(b.o), stroke: col, "stroke-width": 1.4}, svg);
          el("line", {x1: x, x2: x + cw / 2, y1: ys(b.c), y2: ys(b.c), stroke: col, "stroke-width": 1.4}, svg);
          vol(); return;
        }
        if (b.v === 0 && b.h === b.l) { el("line", {x1: x - Math.max(1, cw / 2), x2: x + Math.max(1, cw / 2), y1: ys(b.c), y2: ys(b.c), stroke: css("--ink3"), "stroke-width": 1}, svg); return; }
        el("line", {x1: x, x2: x, y1: ys(b.h), y2: ys(b.l), stroke: col, "stroke-width": 1}, svg);
        const y1 = ys(Math.max(b.o, b.c)), y2 = ys(Math.min(b.o, b.c)), h = Math.max(1, y2 - y1);
        if (isUp && cw > 3) el("rect", {x: x - cw / 2 + 0.5, y: y1 + 0.5, width: cw - 1, height: Math.max(0, h - 1), fill: surf, stroke: col, "stroke-width": 1}, svg);
        else el("rect", {x: x - cw / 2, y: y1, width: cw, height: h, fill: col}, svg);
        vol();
      });
      const clipY = v => Math.max(top, Math.min(priceB, ys(v)));
      // ceilings & floors (stair-step history + labelled current level)
      if (this.show.levels) {
        const step = (key, col, dash, w) => {
          let d = "", prevY = null;
          vis.forEach((b, j) => {
            const v = b[key]; if (v == null) { prevY = null; return; }
            const x = xi(start + j), y = clipY(v);
            d += prevY == null ? `M${x - bw / 2},${y}` : `L${x - bw / 2},${prevY}L${x - bw / 2},${y}`;
            d += `L${x + bw / 2},${y}`; prevY = y;
          });
          if (d) el("path", {d, fill: "none", stroke: col, "stroke-width": w, "stroke-dasharray": dash, opacity: 0.85}, svg);
        };
        step("ceil4", dn, "2 4", 1); step("floor4", up, "2 4", 1);
        step("ceil1", dn, "", 1.3); step("floor1", up, "", 1.3);
        if (lastVis && lastVis.ceil1 != null) {
          const lab = (v, txt, col) => {
            const y = ys(v); if (y < top + 6 || y > priceB - 4) return;
            const w = txt.length * 6.2 + 10;
            el("rect", {x: 6, y: y - 17, width: w, height: 15, rx: 3, fill: css("--surface"), opacity: 0.85}, svg);
            const t = el("text", {x: 11, y: y - 6, "font-size": 10.5, "font-weight": 700, fill: col}, svg); t.textContent = txt;
          };
          lab(lastVis.ceil1, `Ceiling ${this.lvlNames[0]} ${fmtPx(lastVis.ceil1)}`, dn); lab(lastVis.floor1, `Floor ${this.lvlNames[0]} ${fmtPx(lastVis.floor1)}`, up);
          if (lastVis.ceil4 != null && Math.abs(ys(lastVis.ceil4) - ys(lastVis.ceil1)) > 14) lab(lastVis.ceil4, `Ceiling ${this.lvlNames[1]}`, dn);
          if (lastVis.floor4 != null && Math.abs(ys(lastVis.floor4) - ys(lastVis.floor1)) > 14) lab(lastVis.floor4, `Floor ${this.lvlNames[1]}`, up);
        }
      }
      // smooth trend line (EMA 20)
      if (this.show.trend) {
        const pts = vis.map((b, j) => [xi(start + j), ys(b.ema)]);
        let d = `M${pts[0][0]},${pts[0][1]}`;
        for (let j = 1; j < pts.length; j++) { const [x0, y0] = pts[j - 1], [x1, y1] = pts[j]; d += `Q${x0},${y0} ${(x0 + x1) / 2},${(y0 + y1) / 2}`; }
        d += `T${pts[pts.length - 1][0]},${pts[pts.length - 1][1]}`;
        el("path", {d, fill: "none", stroke: css("--accent"), "stroke-width": 2, opacity: 0.9}, svg);
      }
      // EMA 9 / 21, and the 60-second average on the 1s view
      if (this.show.ema) {
        const poly = (key, col, w, dash) => {
          let d = ""; vis.forEach((b, j) => { if (b[key] == null) return; d += (d ? "L" : "M") + xi(start + j) + "," + clipY(b[key]); });
          if (d) el("path", {d, fill: "none", stroke: col, "stroke-width": w, "stroke-dasharray": dash || "", opacity: 0.95}, svg);
        };
        poly("e21", css("--ema21"), 1.5); poly("e9", css("--ema9"), 1.5);
        if (sec) poly("a60", css("--accent"), 2, "5 3");
        const lg = el("text", {x: plotW - 8, y: top + 12, "text-anchor": "end", "font-size": 10.5, "font-weight": 700, fill: ink2}, svg);
        lg.innerHTML = `<tspan fill="${css("--ema9")}">— EMA 9</tspan>  <tspan fill="${css("--ema21")}">— EMA 21</tspan>${sec ? `  <tspan fill="${css("--accent")}">‒ ‒ 60s avg (settles)</tspan>` : ""}`;
      }
      { // extra overlays (off unless enabled): Bollinger bands, VWAP, SMA 50 / 200
        const poly = (key, col, w, dash, op) => {
          let d = ""; vis.forEach((b, j) => { if (b[key] == null) return; d += (d ? "L" : "M") + xi(start + j) + "," + clipY(b[key]); });
          if (d) el("path", {d, fill: "none", stroke: col, "stroke-width": w, "stroke-dasharray": dash || "", opacity: op || 0.95}, svg);
          return d;
        };
        const leg = [];
        if (this.show.bb) {
          const pts = vis.map((b, j) => [xi(start + j), b.bbu, b.bbl]).filter(p => p[1] != null);
          if (pts.length > 1) el("path", {d: "M" + pts.map(p => p[0] + "," + clipY(p[1])).join("L") + "L" + pts.slice().reverse().map(p => p[0] + "," + clipY(p[2])).join("L") + "Z", fill: css("--s1"), opacity: 0.07}, svg);
          poly("bbu", css("--s1"), 1, "", 0.6); poly("bbl", css("--s1"), 1, "", 0.6); poly("bbm", css("--s1"), 1, "4 3", 0.6);
          leg.push([css("--s1"), "BB 20/2"]);
        }
        if (this.show.vwap) { poly("vwap", css("--ink"), 1.6, "6 3", 0.85); leg.push([css("--ink"), "VWAP"]); }
        if (this.show.ma) { poly("sma50", css("--up"), 1.5, "", 0.8); poly("sma200", css("--down"), 1.5, "", 0.8); leg.push([css("--up"), "SMA 50"], [css("--down"), "SMA 200"]); }
        if (leg.length) {
          const t = el("text", {x: plotW - 8, y: top + (this.show.ema ? 26 : 12), "text-anchor": "end", "font-size": 10.5, "font-weight": 700, fill: ink2}, svg);
          t.innerHTML = leg.map(([c, l]) => `<tspan fill="${c}">— ${l}</tspan>`).join("  ");
        }
      }
      if (this.show.book && this.extLevels && this.extLevels.length) {   // order-book walls supplied by the page (opt-in)
        for (const L of this.extLevels) {
          const y = ys(L.p); if (y < top || y > priceB) continue;
          const col = L.side === "bid" ? up : dn;
          el("line", {x1: 0, x2: plotW, y1: y, y2: y, stroke: col, "stroke-width": 1, "stroke-dasharray": "1 3", opacity: 0.9}, svg);
          const t = el("text", {x: plotW - 8, y: y - 3, "text-anchor": "end", "font-size": 10, "font-weight": 700, fill: col}, svg); t.textContent = L.label;
        }
      }
      // rejections and failed breakouts
      if (this.show.rejections) {
        vis.forEach((b, j) => {
          const x = xi(start + j);
          if (b.rejUp) { const y = ys(b.h) - 7; el("path", {d: `M${x - 4},${y - 4}L${x},${y}L${x + 4},${y - 4}`, fill: "none", stroke: dn, "stroke-width": 2}, svg); }
          if (b.rejDn) { const y = ys(b.l) + 7; el("path", {d: `M${x - 4},${y + 4}L${x},${y}L${x + 4},${y + 4}`, fill: "none", stroke: up, "stroke-width": 2}, svg); }
          if ((b.fbUp || b.fbDn) && bw > 5 && this.tf >= 1) {
            const y = b.fbUp ? ys(b.h) - 16 : ys(b.l) + 22;
            const t = el("text", {x, y, "text-anchor": "middle", "font-size": 9.5, "font-weight": 800, fill: b.fbUp ? dn : up}, svg); t.textContent = "FB";
          }
        });
      }
      // slope pane: smoothed trend slope ($/min), area above/below zero
      if (slopeH) {
        const y0p = volBottom + 10, y1p = volBottom + 6 + slopeH, sv = vis.map(b => b.slope);
        const m = Math.max(1e-9, ...sv.map(Math.abs)), sy = v => (y0p + y1p) / 2 - v / m * (y1p - y0p) / 2, zy = sy(0);
        const pts = vis.map((b, j) => [xi(start + j), sy(b.slope)]);
        let line = `M${pts[0][0]},${pts[0][1]}`;
        for (let j = 1; j < pts.length; j++) { const [x0, y0] = pts[j - 1], [x1, y1] = pts[j]; line += `Q${x0},${y0} ${(x0 + x1) / 2},${(y0 + y1) / 2}`; }
        const area = line + `L${pts[pts.length - 1][0]},${zy}L${pts[0][0]},${zy}Z`;
        const id = "clip" + Math.random().toString(36).slice(2);
        const defs = el("defs", {}, svg);
        const cu = el("clipPath", {id: id + "u"}, defs); el("rect", {x: 0, y: y0p - 2, width: plotW, height: zy - y0p + 2}, cu);
        const cd = el("clipPath", {id: id + "d"}, defs); el("rect", {x: 0, y: zy, width: plotW, height: y1p - zy + 2}, cd);
        el("path", {d: area, fill: up, opacity: 0.22, "clip-path": `url(#${id}u)`}, svg);
        el("path", {d: area, fill: dn, opacity: 0.22, "clip-path": `url(#${id}d)`}, svg);
        el("path", {d: line, fill: "none", stroke: up, "stroke-width": 1.6, "clip-path": `url(#${id}u)`}, svg);
        el("path", {d: line, fill: "none", stroke: dn, "stroke-width": 1.6, "clip-path": `url(#${id}d)`}, svg);
        el("line", {x1: 0, x2: plotW, y1: zy, y2: zy, stroke: css("--axis")}, svg);
        const cur = sv[sv.length - 1];
        const t = el("text", {x: 6, y: y0p + 10, "font-size": 10.5, "font-weight": 700, fill: cur >= 0 ? up : dn}, svg);
        t.textContent = Math.abs(cur) < 0.005 ? "Trend slope flat →" : `Trend slope ${cur >= 0 ? "+" : "−"}$${Math.abs(cur).toFixed(2)}/min ${cur >= 0 ? "↗" : "↘"}`;
        if (Math.abs(cur) < 0.005) t.setAttribute("fill", css("--ink2"));
      }
      // RSI 14 pane
      if (rsiH) {
        const y0r = volBottom + (slopeH ? slopeH + 14 : 8), y1r = y0r + rsiH - 4, ry = v => y1r - v / 100 * (y1r - y0r);
        el("line", {x1: 0, x2: plotW, y1: y0r - 4, y2: y0r - 4, stroke: grid}, svg);
        el("rect", {x: 0, y: ry(70), width: plotW, height: ry(30) - ry(70), fill: css("--accent"), opacity: 0.05}, svg);
        for (const v of [30, 70]) { el("line", {x1: 0, x2: plotW, y1: ry(v), y2: ry(v), stroke: grid, "stroke-dasharray": "3 3"}, svg);
          const t = el("text", {x: plotW + 8, y: ry(v) + 4, "font-size": 10, fill: ink2}, svg); t.textContent = v; }
        let d = ""; vis.forEach((b, j) => { if (b.rsi == null) return; d += (d ? "L" : "M") + xi(start + j) + "," + ry(b.rsi); });
        if (d) el("path", {d, fill: "none", stroke: css("--accent"), "stroke-width": 1.5}, svg);
        const cur = lastVis && lastVis.rsi;
        const t = el("text", {x: 6, y: y0r + 9, "font-size": 10.5, "font-weight": 700, fill: cur > 70 ? dn : cur < 30 ? up : ink2}, svg);
        t.textContent = cur == null ? "RSI 14" : `RSI 14  ${cur.toFixed(0)}${cur > 70 ? " overbought" : cur < 30 ? " oversold" : ""}`;
      }
      // target line
      if (this.strike) {
        const y = ys(this.strike);
        if (y <= top || y >= priceB) {
          const ey = y <= top ? top + 10 : priceB - 10;
          tag(svg, plotW, ey, (y <= top ? "↑ " : "↓ ") + fmtPx(this.strike), css("--warn"), "#0b0b0b");
          const t = el("text", {x: plotW - 8, y: y <= top ? ey + 22 : ey - 14, "text-anchor": "end", "font-size": 11, fill: css("--warn"), "font-weight": 700}, svg);
          t.textContent = `Target ${y <= top ? "above" : "below"}`;
        }
        if (y > top && y < priceB) {
          el("line", {x1: 0, x2: plotW, y1: y, y2: y, stroke: css("--warn"), "stroke-dasharray": "6 4", "stroke-width": 1.2}, svg);
          const ly = this.offset === 0 ? ys(this.bars[n - 1].c) : -99;
          const ty = Math.abs(y - ly) < 19 ? (y <= ly ? ly - 19 : ly + 19) : y;  // keep both price tags readable
          tag(svg, plotW, ty, fmtPx(this.strike), css("--warn"), "#0b0b0b");
          const t = el("text", {x: plotW - 8, y: y + 14, "text-anchor": "end", "font-size": 11, fill: css("--warn"), "font-weight": 700}, svg); t.textContent = "Target";
        }
      }
      // mapping for drawings / tools
      const tfms = this.tf * 60000;
      this._m = {x0: xi(start), t0: this.bars[start].t, bw, tfms, lo, hi, top, priceB, plotW, log: logY};
      // user drawings: horizontal lines and trend lines (drag to move, Delete to remove)
      const dcol = css("--s2");
      for (const d of this.drawings) {
        const selected = d.id === this.sel, w = selected ? 2.4 : 1.6;
        if (d.type === "h") {
          const y = ys(d.p); if (y < top || y > priceB) continue;
          el("line", {x1: 0, x2: plotW, y1: y, y2: y, stroke: dcol, "stroke-width": w}, svg);
          tag(svg, plotW, y, fmtPx(d.p), dcol, "#ffffff");
        } else {
          const x1 = this.tToX(d.t1), y1 = ys(d.p1), x2 = this.tToX(d.t2), y2 = ys(d.p2);
          el("line", {x1, y1, x2, y2, stroke: dcol, "stroke-width": w}, svg);
          const slope = (d.p2 - d.p1) / ((d.t2 - d.t1) / 60000 || 1);
          const t = el("text", {x: (x1 + x2) / 2 + 6, y: (y1 + y2) / 2 - 6, "font-size": 10.5, "font-weight": 700, fill: dcol}, svg);
          t.textContent = `${slope >= 0 ? "+" : "−"}$${Math.abs(slope).toFixed(2)}/min`;
          if (selected) [[x1, y1], [x2, y2]].forEach(([x, y]) => el("circle", {cx: x, cy: y, r: 5, fill: css("--surface"), stroke: dcol, "stroke-width": 2}, svg));
        }
      }
      if (this.pending) {
        const x = this.tToX(this.pending.t), y = ys(this.pending.p);
        el("circle", {cx: x, cy: y, r: 5, fill: dcol}, svg);
        if (this.hoverX != null) el("line", {x1: x, y1: y, x2: this.hoverX, y2: this.hoverY, stroke: dcol, "stroke-dasharray": "4 3"}, svg);
      }
      // markers
      for (const mk of this.markers) {
        const tf = this.tf * 60000, i = this.bars.findIndex(b => b.t === Math.floor(mk.t / tf) * tf);
        if (i < start || i >= end) continue;
        const b = this.bars[i], x = xi(i), isUp = mk.side === "UP", col = isUp ? up : dn;
        const y = isUp ? ys(b.l) + 14 : ys(b.h) - 14;
        el("path", {d: isUp ? `M${x},${y - 6}l6,9h-12z` : `M${x},${y + 6}l6,-9h-12z`, fill: col, stroke: surf, "stroke-width": 1}, svg);
        const t = el("text", {x, y: isUp ? y + 15 : y - 9, "text-anchor": "middle", "font-size": 10.5, "font-weight": 700, fill: col}, svg); t.textContent = mk.label;
      }
      // last price tag
      const last = this.bars[n - 1];
      if (this.offset === 0) {
        const y = ys(last.c), col = last.c >= last.o ? up : dn;
        el("line", {x1: 0, x2: plotW, y1: y, y2: y, stroke: col, "stroke-dasharray": "2 3", opacity: 0.7}, svg);
        tag(svg, plotW, y, fmtPx(last.c), col, "#ffffff");
      }
      // crosshair
      let hb = last;
      if (this.hoverX != null && this.hoverX < plotW) {
        const i = Math.max(start, Math.min(end - 1, Math.round((this.hoverX - (this.count - (end - start)) * bw) / bw - 0.5 + start)));
        hb = this.bars[i];
        const x = xi(i), cr = css("--cross");
        el("line", {x1: x, x2: x, y1: top, y2: H - axB, stroke: cr, "stroke-dasharray": "3 3"}, svg);
        if (this.hoverY > top && this.hoverY < priceB) {
          el("line", {x1: 0, x2: plotW, y1: this.hoverY, y2: this.hoverY, stroke: cr, "stroke-dasharray": "3 3"}, svg);
          tag(svg, plotW, this.hoverY, fmtPx(this.yToP(this.hoverY)), css("--surface2"), css("--ink"));
        }
      }
      if (this.onHover && hb) this.onHover(hb, fmtPx, fmtVol);
      function tag(svg, x, y, text, bg, fg) {
        el("rect", {x: x + 1, y: y - 9, width: axR - 3, height: 18, rx: 3, fill: bg}, svg);
        const t = el("text", {x: x + 7, y: y + 4, "font-size": 11, "font-weight": 700, fill: fg, "font-variant-numeric": "tabular-nums"}, svg); t.textContent = text;
      }
    }
  }
  window.CandleChart = CandleChart;

  /** "Chance of UP" through the current 15-minute window: live fair value (every second),
   *  Kalshi mid when available, and the model's checks at minutes 0/5/10. */
  function probChart(host, {live = [], kalshi = [], model = [], nowMin = 0}) {
    const W = host.clientWidth, H = host.clientHeight;
    if (!W || !H) return;
    host.innerHTML = "";
    const svg = el("svg", {width: W, height: H}, host);
    const L = 40, R = 12, T = 22, Bm = 22, xs = m => L + m / 15 * (W - L - R), ys = p => T + (1 - p) * (H - T - Bm);
    const grid = css("--grid"), ink2 = css("--ink2");
    [0, 0.25, 0.5, 0.75, 1].forEach(p => {
      el("line", {x1: L, x2: W - R, y1: ys(p), y2: ys(p), stroke: p === 0.5 ? css("--axis") : grid, "stroke-dasharray": p === 0.5 ? "4 4" : ""}, svg);
      const t = el("text", {x: L - 6, y: ys(p) + 4, "text-anchor": "end", "font-size": 11, fill: ink2}, svg); t.textContent = Math.round(p * 100) + "%";
    });
    [0, 5, 8, 10, 14, 15].forEach(m => {
      el("line", {x1: xs(m), x2: xs(m), y1: T, y2: H - Bm, stroke: grid}, svg);
      const t = el("text", {x: xs(m), y: H - 6, "text-anchor": "middle", "font-size": 11, fill: ink2}, svg); t.textContent = m === 15 ? "close" : `m${m}`;
    });
    el("rect", {x: xs(14), y: T, width: xs(15) - xs(14), height: H - T - Bm, fill: css("--warn"), opacity: 0.07}, svg);
    const path = (pts, col, w, dash) => {
      if (pts.length < 2) return;
      el("path", {d: pts.map((p, i) => `${i ? "L" : "M"}${xs(p[0]).toFixed(1)},${ys(p[1]).toFixed(1)}`).join(""), fill: "none", stroke: col, "stroke-width": w, "stroke-dasharray": dash || "", "stroke-linejoin": "round"}, svg);
    };
    path(kalshi, css("--s2"), 2, "5 3");
    path(live, css("--accent"), 2);
    model.forEach(m => {
      el("circle", {cx: xs(m.k), cy: ys(m.p), r: 5.5, fill: css("--ink"), stroke: css("--surface"), "stroke-width": 2}, svg);
      const t = el("text", {x: xs(m.k) + 8, y: ys(m.p) - 7, "font-size": 11, "font-weight": 700, fill: css("--ink")}, svg); t.textContent = `model ${Math.round(m.p * 100)}%`;
    });
    if (nowMin <= 15) el("line", {x1: xs(nowMin), x2: xs(nowMin), y1: T, y2: H - Bm, stroke: css("--cross"), "stroke-dasharray": "2 3"}, svg);
    const lg = [["Live fair chance", css("--accent"), ""], ["Kalshi price", css("--s2"), "5 3"], ["Model check", css("--ink"), "dot"]];
    let x = L;
    lg.forEach(([name, col, dash]) => {
      if (dash === "dot") el("circle", {cx: x + 5, cy: 9, r: 4, fill: col}, svg);
      else el("line", {x1: x, x2: x + 14, y1: 9, y2: 9, stroke: col, "stroke-width": 2, "stroke-dasharray": dash}, svg);
      const t = el("text", {x: x + 18, y: 13, "font-size": 11.5, fill: ink2}, svg); t.textContent = name;
      x += 24 + name.length * 6.6;
    });
  }
  window.probChart = probChart;
})();
