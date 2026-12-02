// Dependency-free SVG candlestick chart: price + volume panes, crosshair with OHLC
// readout, wheel/pinch zoom, drag pan, live last-price tag, target line, signal markers.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const el = (tag, a, p) => { const e = document.createElementNS(NS, tag); for (const k in a) e.setAttribute(k, a[k]); if (p) p.appendChild(e); return e; };
  const fmtPx = v => v.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const fmtVol = v => v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
  function niceStep(range, n) { const raw = range / n, mag = Math.pow(10, Math.floor(Math.log10(raw))); return [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= raw); }
  const timeLbl = t => { const d = new Date(t); return d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}); };

  class CandleChart {
    constructor(host, {onHover} = {}) {
      this.host = host; this.onHover = onHover;
      this.raw = []; this.tf = 1; this.count = 120; this.offset = 0; // offset = bars hidden on the right
      this.markers = []; this.strike = null; this.win = null; this.hoverI = null;
      host.addEventListener("wheel", e => { e.preventDefault(); this.zoom(e.deltaY > 0 ? 1.15 : 1 / 1.15); }, {passive: false});
      let drag = null, pinch = null;
      host.addEventListener("pointerdown", e => { drag = {x: e.clientX, off: this.offset}; host.setPointerCapture(e.pointerId); });
      host.addEventListener("pointerup", () => { drag = null; });
      host.addEventListener("pointercancel", () => { drag = null; });
      host.addEventListener("pointermove", e => {
        const r = host.getBoundingClientRect();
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
    zoom(f) { this.count = Math.max(20, Math.min(600, Math.round(this.count * f))); this.render(); }
    setCount(n) { this.count = n; this.offset = 0; this.render(); }
    setTf(tf) { this.tf = tf; this.offset = 0; this.aggregate(); this.render(); }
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
    }
    render() {
      const host = this.host, W = host.clientWidth, H = host.clientHeight;
      if (!W || !H || !this.bars || !this.bars.length) return;
      const axR = 70, axB = 22, top = 8, volH = Math.round((H - axB - top) * 0.16), priceB = H - axB - volH - 6;
      const plotW = W - axR; this.plotW = plotW;
      const n = this.bars.length, end = n - this.offset, start = Math.max(0, end - this.count);
      const vis = this.bars.slice(start, end), bw = plotW / this.count;
      let lo = Math.min(...vis.map(b => b.l)), hi = Math.max(...vis.map(b => b.h));
      if (this.strike && this.offset < 5) { lo = Math.min(lo, this.strike); hi = Math.max(hi, this.strike); }
      const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
      const ys = v => top + (hi - v) / (hi - lo) * (priceB - top);
      const xi = i => (i - start + 0.5) * bw + (this.count - (end - start)) * bw; // right-aligned
      const vmax = Math.max(...vis.map(b => b.v)) || 1, vy0 = H - axB;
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
      const every = Math.max(1, Math.ceil(80 / bw));
      vis.forEach((b, j) => {
        const i = start + j, x = xi(i);
        if (i % every === 0) {
          el("line", {x1: x, x2: x, y1: top, y2: vy0, stroke: grid}, svg);
          const t = el("text", {x, y: H - 6, "text-anchor": "middle", "font-size": 11, fill: ink2}, svg); t.textContent = timeLbl(b.t);
        }
      });
      el("line", {x1: plotW, x2: plotW, y1: 0, y2: H - axB, stroke: css("--axis")}, svg);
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
      vis.forEach((b, j) => {
        const i = start + j, x = xi(i), isUp = b.c >= b.o, col = isUp ? up : dn;
        el("line", {x1: x, x2: x, y1: ys(b.h), y2: ys(b.l), stroke: col, "stroke-width": 1}, svg);
        const y1 = ys(Math.max(b.o, b.c)), y2 = ys(Math.min(b.o, b.c)), h = Math.max(1, y2 - y1);
        if (isUp && cw > 3) el("rect", {x: x - cw / 2 + 0.5, y: y1 + 0.5, width: cw - 1, height: Math.max(0, h - 1), fill: surf, stroke: col, "stroke-width": 1}, svg);
        else el("rect", {x: x - cw / 2, y: y1, width: cw, height: h, fill: col}, svg);
        const vh = b.v / vmax * (volH - 2);
        el("rect", {x: x - cw / 2, y: vy0 - vh, width: cw, height: vh, fill: col, opacity: 0.35}, svg);
      });
      // target line
      if (this.strike) {
        const y = ys(this.strike);
        if (y > top && y < priceB) {
          el("line", {x1: 0, x2: plotW, y1: y, y2: y, stroke: css("--warn"), "stroke-dasharray": "6 4", "stroke-width": 1.2}, svg);
          const ly = this.offset === 0 ? ys(this.bars[n - 1].c) : -99;
          const ty = Math.abs(y - ly) < 19 ? (y <= ly ? ly - 19 : ly + 19) : y;  // keep both price tags readable
          tag(svg, plotW, ty, fmtPx(this.strike), css("--warn"), "#0b0b0b");
          const t = el("text", {x: 8, y: y - 6, "font-size": 11, fill: css("--warn"), "font-weight": 600}, svg); t.textContent = "Target";
        }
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
        el("line", {x1: x, x2: x, y1: top, y2: vy0, stroke: cr, "stroke-dasharray": "3 3"}, svg);
        if (this.hoverY > top && this.hoverY < priceB) {
          el("line", {x1: 0, x2: plotW, y1: this.hoverY, y2: this.hoverY, stroke: cr, "stroke-dasharray": "3 3"}, svg);
          tag(svg, plotW, this.hoverY, fmtPx(hi - (this.hoverY - top) / (priceB - top) * (hi - lo)), css("--surface2"), css("--ink"));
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
})();
