// Small dependency-free SVG charts with hover tooltips. Colors come from CSS custom properties (styles.css).
import { useState, useRef, useLayoutEffect } from "react";

const scale = (d0, d1, r0, r1) => {
  const k = d1 === d0 ? 0 : (r1 - r0) / (d1 - d0);
  return (v) => r0 + (v - d0) * k;
};
const ticks = (lo, hi, n = 5) => {
  if (!isFinite(lo) || !isFinite(hi) || lo === hi) return [lo];
  const step0 = (hi - lo) / n, p = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= step0) || step0;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-12; v += step) out.push(+v.toPrecision(12));
  return out;
};
const fmtDate = (t) => new Date(t).toISOString().slice(0, 10);
export const fmt = (v, d = 4) => (v === null || v === undefined || Number.isNaN(v) ? "–" : Number(v).toFixed(d));

function useWidth() {
  const ref = useRef(null);
  const [w, setW] = useState(600);
  useLayoutEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver((e) => setW(Math.max(280, e[0].contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

export function Tip({ tip }) {
  if (!tip) return null;
  return (
    <div className="tip" style={{ left: tip.x + 14, top: tip.y + 14 }}>
      {tip.lines.map((l, i) => (
        <div key={i}>{l}</div>
      ))}
    </div>
  );
}

function nearest(points, x) {
  let lo = 0, hi = points.length - 1;
  if (hi < 0) return null;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (points[mid].x < x) lo = mid; else hi = mid;
  }
  return Math.abs(points[lo].x - x) <= Math.abs(points[hi].x - x) ? points[lo] : points[hi];
}

/** series: [{name, color, points:[{x:number(ms), y}], fill?:bool}] */
export function LineChart({ series, height = 220, yFmt = (v) => fmt(v, 3), refY = null, refLabel = "", legend = true }) {
  const [ref, W] = useWidth();
  const [tip, setTip] = useState(null);
  const [hx, setHx] = useState(null);
  const m = { l: 56, r: 12, t: 10, b: 26 };
  const all = series.flatMap((s) => s.points.filter((p) => p.y !== null && isFinite(p.y)));
  if (!all.length) return <div ref={ref} className="muted">No data.</div>;
  let x0 = Math.min(...all.map((p) => p.x)), x1 = Math.max(...all.map((p) => p.x));
  let y0 = Math.min(...all.map((p) => p.y)), y1 = Math.max(...all.map((p) => p.y));
  if (refY !== null) { y0 = Math.min(y0, refY); y1 = Math.max(y1, refY); }
  if (series.some((s) => s.fill)) y1 = Math.max(y1, 0);
  const pad = (y1 - y0) * 0.06 || 1e-3; y0 -= pad; y1 += pad;
  const X = scale(x0, x1, m.l, W - m.r), Y = scale(y0, y1, height - m.b, m.t);
  const path = (pts) => {
    let d = "", pen = false;
    for (const p of pts) {
      if (p.y === null || !isFinite(p.y)) { pen = false; continue; }
      d += (pen ? "L" : "M") + X(p.x).toFixed(1) + "," + Y(p.y).toFixed(1); pen = true;
    }
    return d;
  };
  const xt = ticks(x0, x1, Math.max(2, Math.floor(W / 140)));
  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const xv = x0 + ((e.clientX - r.left - m.l) / (W - m.l - m.r)) * (x1 - x0);
    const lines = [];
    let first = null;
    for (const s of series) {
      const p = nearest(s.points, xv);
      if (!p) continue;
      first = first || p;
      lines.push(`${s.name}: ${p.y === null ? "–" : yFmt(p.y)}`);
    }
    if (!first) return;
    setHx(first.x);
    setTip({ x: e.clientX, y: e.clientY, lines: [fmtDate(first.x), ...lines] });
  };
  return (
    <div ref={ref}>
      {legend && series.length > 1 && (
        <div className="legend">
          {series.map((s) => (
            <span key={s.name}><i style={{ background: s.color }} />{s.name}</span>
          ))}
          {refY !== null && refLabel && <span><i style={{ background: "var(--neutral)", height: 1 }} />{refLabel}</span>}
        </div>
      )}
      <svg width={W} height={height} onMouseMove={onMove} onMouseLeave={() => { setTip(null); setHx(null); }} role="img">
        <g className="grid">
          {ticks(y0, y1, 4).map((v) => (
            <g key={v}>
              <line x1={m.l} x2={W - m.r} y1={Y(v)} y2={Y(v)} />
              <text x={m.l - 6} y={Y(v) + 4} textAnchor="end">{yFmt(v)}</text>
            </g>
          ))}
        </g>
        {xt.map((v) => (
          <text key={v} x={X(v)} y={height - 8} textAnchor="middle">{fmtDate(v)}</text>
        ))}
        {refY !== null && <line x1={m.l} x2={W - m.r} y1={Y(refY)} y2={Y(refY)} stroke="var(--neutral)" strokeDasharray="4 4" />}
        {series.map((s) =>
          s.fill ? (
            <path key={s.name + "f"} d={path(s.points) + `L${X(s.points.at(-1).x)},${Y(0)}L${X(s.points[0].x)},${Y(0)}Z`}
              fill={s.color} opacity={0.18} />
          ) : null
        )}
        {series.map((s) => (
          <path key={s.name} d={path(s.points)} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" />
        ))}
        {hx !== null && <line x1={X(hx)} x2={X(hx)} y1={m.t} y2={height - m.b} stroke="var(--text-secondary)" strokeWidth={1} />}
      </svg>
      <Tip tip={tip} />
    </div>
  );
}

/** Reliability diagram: points (mean forecast, observed frequency) with the perfect-calibration diagonal. */
export function Reliability({ table, height = 260 }) {
  const [ref, W0] = useWidth();
  const [tip, setTip] = useState(null);
  const W = Math.min(W0, 420);
  const m = { l: 44, r: 10, t: 10, b: 30 };
  const rows = (table || []).filter((r) => r.n > 0);
  const ps = rows.flatMap((r) => [r.p_mean, r.y_mean]);
  const lo = Math.max(0, Math.min(0.4, ...ps) - 0.02), hi = Math.min(1, Math.max(0.6, ...ps) + 0.02);
  const X = scale(lo, hi, m.l, W - m.r), Y = scale(lo, hi, height - m.b, m.t);
  const nMax = Math.max(1, ...rows.map((r) => r.n));
  return (
    <div ref={ref}>
      <svg width={W} height={height} role="img">
        <g className="grid">
          {ticks(lo, hi, 4).map((v) => (
            <g key={v}>
              <line x1={m.l} x2={W - m.r} y1={Y(v)} y2={Y(v)} />
              <text x={m.l - 6} y={Y(v) + 4} textAnchor="end">{v.toFixed(2)}</text>
              <text x={X(v)} y={height - 12} textAnchor="middle">{v.toFixed(2)}</text>
            </g>
          ))}
        </g>
        <line x1={X(lo)} y1={Y(lo)} x2={X(hi)} y2={Y(hi)} stroke="var(--neutral)" strokeDasharray="4 4" />
        <path d={rows.map((r, i) => (i ? "L" : "M") + X(r.p_mean) + "," + Y(r.y_mean)).join("")} fill="none" stroke="var(--series-1)" strokeWidth={2} />
        {rows.map((r) => (
          <circle key={r.bin} cx={X(r.p_mean)} cy={Y(r.y_mean)} r={4 + 6 * Math.sqrt(r.n / nMax)} fill="var(--series-1)"
            stroke="var(--surface-1)" strokeWidth={2}
            onMouseMove={(e) => setTip({ x: e.clientX, y: e.clientY, lines: [`bin ${r.bin}`, `forecast ${fmt(r.p_mean, 3)}`, `observed ${fmt(r.y_mean, 3)}`, `n = ${r.n}`] })}
            onMouseLeave={() => setTip(null)} />
        ))}
        <text x={W - m.r} y={height - 1} textAnchor="end">forecast P(up)</text>
      </svg>
      <Tip tip={tip} />
    </div>
  );
}

/** Horizontal dot + 95% interval per row, with a zero reference. rows: [{label, v, lo, hi}] */
export function CIDots({ rows, fmtV = (v) => fmt(v, 4), zeroLabel = "0" }) {
  const [ref, W] = useWidth();
  const [tip, setTip] = useState(null);
  const rowH = 26, m = { l: 130, r: 16, t: 6, b: 24 };
  const ok = rows.filter((r) => r.v !== null && r.v !== undefined);
  if (!ok.length) return <div ref={ref} className="muted">No comparison available.</div>;
  const vals = ok.flatMap((r) => [r.v, r.lo ?? r.v, r.hi ?? r.v, 0]);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  const pad = (hi - lo) * 0.08 || 1e-4; lo -= pad; hi += pad;
  const H = m.t + m.b + rowH * ok.length;
  const X = scale(lo, hi, m.l, W - m.r);
  return (
    <div ref={ref}>
      <svg width={W} height={H} role="img">
        <g className="grid">
          {ticks(lo, hi, 4).map((v) => (
            <g key={v}><line x1={X(v)} x2={X(v)} y1={m.t} y2={H - m.b} /><text x={X(v)} y={H - 6} textAnchor="middle">{fmtV(v)}</text></g>
          ))}
        </g>
        <line x1={X(0)} x2={X(0)} y1={m.t} y2={H - m.b} stroke="var(--text-secondary)" />
        {ok.map((r, i) => {
          const y = m.t + rowH * i + rowH / 2;
          return (
            <g key={r.label}
              onMouseMove={(e) => setTip({ x: e.clientX, y: e.clientY, lines: [r.label, `estimate ${fmtV(r.v)}`, `95% CI [${fmtV(r.lo)}, ${fmtV(r.hi)}]`] })}
              onMouseLeave={() => setTip(null)}>
              <rect x={0} y={y - rowH / 2} width={W} height={rowH} fill="transparent" />
              <text x={m.l - 8} y={y + 4} textAnchor="end" style={{ fill: "var(--text-primary)" }}>{r.label}</text>
              {r.lo !== null && r.lo !== undefined && <line x1={X(r.lo)} x2={X(r.hi)} y1={y} y2={y} stroke="var(--series-1)" strokeWidth={2} />}
              <circle cx={X(r.v)} cy={y} r={5} fill="var(--series-1)" stroke="var(--surface-1)" strokeWidth={2} />
            </g>
          );
        })}
        <text x={X(0) + 4} y={m.t + 10}>{zeroLabel}</text>
      </svg>
      <Tip tip={tip} />
    </div>
  );
}

/** Heat grid (sequential blue): rows x cols, values in [0, 1]. */
export function Heat({ rows, cols, value, label }) {
  const [tip, setTip] = useState(null);
  const ramp = ["var(--surface-2)", "var(--seq-1)", "var(--seq-2)", "var(--seq-3)", "var(--seq-4)", "var(--seq-5)"];
  const vmax = Math.max(1e-9, ...rows.flatMap((r) => cols.map((c) => value(r, c) || 0)));
  const color = (v) => ramp[Math.min(5, Math.ceil((v / vmax) * 5))];
  return (
    <div className="scroll">
      <table style={{ width: "auto" }}>
        <thead><tr><th>{label}</th>{cols.map((c) => <th key={c} style={{ fontSize: 11 }}>{c}</th>)}</tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r}>
              <td>{r}</td>
              {cols.map((c) => {
                const v = value(r, c) || 0;
                return (
                  <td key={c} style={{ padding: 2 }}
                    onMouseMove={(e) => setTip({ x: e.clientX, y: e.clientY, lines: [`${r} · fold ${c}`, `weight ${fmt(v, 3)}`] })}
                    onMouseLeave={() => setTip(null)}>
                    <div style={{ width: 22, height: 16, borderRadius: 3, background: color(v) }} />
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <Tip tip={tip} />
    </div>
  );
}

/** Drift events on a time strip, one row per detector. */
export function DriftStrip({ events, start, end }) {
  const [ref, W] = useWidth();
  const [tip, setTip] = useState(null);
  const dets = [...new Set(events.map((e) => e.detector))];
  if (!events.length) return <div ref={ref} className="muted">No drift events recorded.</div>;
  const rowH = 24, m = { l: 120, r: 12, t: 6, b: 24 };
  const H = m.t + m.b + rowH * dets.length;
  const ts = events.map((e) => Date.parse(e.time));
  const x0 = start ? Date.parse(start) : Math.min(...ts), x1 = end ? Date.parse(end) : Math.max(...ts);
  const X = scale(x0, x1, m.l, W - m.r);
  return (
    <div ref={ref}>
      <svg width={W} height={H} role="img">
        {ticks(x0, x1, Math.max(2, Math.floor(W / 140))).map((v) => (
          <text key={v} x={X(v)} y={H - 6} textAnchor="middle">{fmtDate(v)}</text>
        ))}
        {dets.map((d, i) => (
          <g key={d}>
            <line x1={m.l} x2={W - m.r} y1={m.t + rowH * i + rowH / 2} y2={m.t + rowH * i + rowH / 2} stroke="var(--grid)" />
            <text x={m.l - 8} y={m.t + rowH * i + rowH / 2 + 4} textAnchor="end" style={{ fill: "var(--text-primary)" }}>{d.replace("_", " ")}</text>
          </g>
        ))}
        {events.map((e, k) => {
          const i = dets.indexOf(e.detector);
          return (
            <circle key={k} cx={X(Date.parse(e.time))} cy={m.t + rowH * i + rowH / 2} r={4.5} fill="var(--series-2)" opacity={0.85}
              stroke="var(--surface-1)" strokeWidth={1.5}
              onMouseMove={(ev) => setTip({ x: ev.clientX, y: ev.clientY, lines: [e.time.slice(0, 16), `${e.detector}${e.model ? " · " + e.model : ""}`, `stat ${fmt(e.stat, 3)}`] })}
              onMouseLeave={() => setTip(null)} />
          );
        })}
      </svg>
      <Tip tip={tip} />
    </div>
  );
}
