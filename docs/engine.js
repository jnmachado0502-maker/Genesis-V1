/* Genesis V1 in-browser engine: the same causal features and model as the Python
 * package (btc15m/features.py + the exported model), so the website can make live
 * predictions with no server. Parity with Python is checked by tests/test_engine_js.py.
 *
 * Bars: arrays on a regular 1-minute grid (t = minute OPEN time in ms, UTC).
 */
(function (root) {
  "use strict";
  const VOL_FLOOR = 5e-5, WARMUP = 1440 + 30, MIN = 60000;
  const f32 = Math.fround;
  const LN2 = Math.log(2), SQRTPI = Math.sqrt(Math.PI);

  // ---------- normal distribution (log Phi accurate in the tails, like scipy.special.log_ndtr)
  function erfSeries(x) { // erf for 0 <= x < 3, positive-term series (no cancellation)
    let term = x, sum = x;
    for (let n = 1; n < 200; n++) { term *= 2 * x * x / (2 * n + 1); sum += term; if (term < sum * 1e-17) break; }
    return 2 / SQRTPI * Math.exp(-x * x) * sum;
  }
  function erfcScaledCF(x) { // erfc(x) * exp(x^2) for x >= 3, continued fraction
    let f = x;
    for (let n = 80; n >= 1; n--) f = x + (n / 2) / f;
    return 1 / (SQRTPI * f);
  }
  function erfcPos(x) { return x < 3 ? 1 - erfSeries(x) : Math.exp(-x * x) * erfcScaledCF(x); }
  function logErfc(x) {
    if (x < 0) return Math.log(2 - erfcPos(-x));
    if (x < 3) return Math.log(1 - erfSeries(x));
    return -x * x + Math.log(erfcScaledCF(x));
  }
  const logNdtr = z => Math.log(0.5) + logErfc(-z / Math.SQRT2);
  const ndtr = z => Math.exp(logNdtr(z));
  const sigmoid = x => 1 / (1 + Math.exp(-x));

  // ---------- bars
  /** raw: [{t (ms or s), open, high, low, close, volume}] -> regular grid with stale flags */
  function normalizeBars(raw) {
    const rows = raw.map(r => ({t: r.t < 1e11 ? r.t * 1000 : r.t, o: +r.open, h: +r.high, l: +r.low, c: +r.close, v: +r.volume}))
      .filter(r => r.l > 0 && r.l <= Math.min(r.o, r.c) && r.h >= Math.max(r.o, r.c) && r.v >= 0)
      .sort((a, b) => a.t - b.t);
    const B = {t: [], o: [], h: [], l: [], c: [], v: [], stale: []};
    let prev = null;
    for (const r of rows) {
      if (prev && r.t <= prev.t) continue;
      if (prev) for (let t = prev.t + MIN; t < r.t; t += MIN) push(t, prev.c, prev.c, prev.c, prev.c, 0, true);
      push(r.t, r.o, r.h, r.l, r.c, r.v, r.v <= 0);
      prev = r;
    }
    function push(t, o, h, l, c, v, s) { B.t.push(t); B.o.push(o); B.h.push(h); B.l.push(l); B.c.push(c); B.v.push(v); B.stale.push(s); }
    return B;
  }
  // Minute-by-minute average of several exchanges' candles (mirrors btc15m.data.composite):
  // OHLC mean over the sources that traded in that minute, volume summed.
  function compositeRows(lists) {
    lists = lists.filter(l => l && l.length);
    if (lists.length <= 1) return lists[0] || [];
    const acc = new Map();
    for (const l of lists) for (const r0 of l) {
      const t = r0.t < 1e11 ? r0.t * 1000 : r0.t, o = +r0.open, h = +r0.high, lo = +r0.low, c = +r0.close, v = +r0.volume;
      if (!(lo > 0 && lo <= Math.min(o, c) && h >= Math.max(o, c) && v > 0)) continue;
      const a = acc.get(t) || {t, open: 0, high: 0, low: 0, close: 0, volume: 0, n: 0};
      a.open += o; a.high += h; a.low += lo; a.close += c; a.volume += v; a.n += 1; acc.set(t, a);
    }
    return [...acc.values()].sort((x, y) => x.t - y.t).map(a => ({t: a.t, open: a.open / a.n, high: a.high / a.n, low: a.low / a.n, close: a.close / a.n, volume: a.volume}));
  }
  const avgPx = (B, i) => (B.o[i] + B.h[i] + B.l[i] + B.c[i]) / 4;

  // ---------- rolling helpers over [a, b] inclusive; NaN if out of range
  function win(a, b, n) { return a >= 0 && b < n; }
  function rmax(x, a, b) { if (a < 0) return NaN; let m = -Infinity; for (let i = a; i <= b; i++) if (x[i] > m) m = x[i]; return m; }
  function rmin(x, a, b) { if (a < 0) return NaN; let m = Infinity; for (let i = a; i <= b; i++) if (x[i] < m) m = x[i]; return m; }
  function rsum(f, a, b) { if (a < 0) return NaN; let s = 0; for (let i = a; i <= b; i++) { const v = f(i); if (Number.isNaN(v)) return NaN; s += v; } return s; }
  function rmean(f, a, b) { return rsum(f, a, b) / (b - a + 1); }
  function rstd(f, a, b) { // ddof = 1, pandas rolling().std()
    if (a < 0) return NaN; const n = b - a + 1; let m = 0;
    for (let i = a; i <= b; i++) { const v = f(i); if (Number.isNaN(v)) return NaN; m += v; }
    m /= n; let s = 0; for (let i = a; i <= b; i++) { const d = f(i) - m; s += d * d; }
    return Math.sqrt(s / (n - 1));
  }

  // pandas Series.ewm(halflife=60, min_periods=60).std() (adjust=True, bias=False, ignore_na=False)
  function ewmStd(x, halflife, minp) {
    const alpha = 1 - Math.exp(Math.log(0.5) / halflife), owf = 1 - alpha, nw = 1;
    const out = new Array(x.length).fill(NaN);
    let mean = x[0], cov = 0, sw = 1, sw2 = 1, ow = 1, nobs = Number.isNaN(x[0]) ? 0 : 1;
    if (nobs >= minp) out[0] = NaN;
    for (let i = 1; i < x.length; i++) {
      const cur = x[i], obs = !Number.isNaN(cur);
      nobs += obs ? 1 : 0;
      if (!Number.isNaN(mean)) {
        sw *= owf; sw2 *= owf * owf; ow *= owf;
        if (obs) {
          const old = mean;
          if (mean !== cur) mean = (ow * old + nw * cur) / (ow + nw);
          cov = (ow * (cov + (old - mean) * (old - mean)) + nw * (cur - mean) * (cur - mean)) / (ow + nw);
          sw += nw; sw2 += nw * nw; ow += nw;
        }
      } else if (obs) { mean = cur; }
      if (nobs >= minp) { const num = sw * sw, den = num - sw2; out[i] = den > 0 ? Math.sqrt(num / den * cov) : NaN; }
    }
    return out;
  }
  function ewmMean(x, span) { // adjust=True
    const a = 2 / (span + 1), d = 1 - a, out = new Array(x.length);
    let num = 0, den = 0;
    for (let i = 0; i < x.length; i++) { num = x[i] + d * num; den = 1 + d * den; out[i] = num / den; }
    return out;
  }

  /** Per-minute features at as-of index t (bars <= t only). Returns {vol, feats}. */
  function minuteFeatures(B, t, cache) {
    const n = B.c.length;
    if (!cache.vol || cache.n !== n || cache.last !== B.t[n - 1]) {
      const r1 = B.c.map((c, i) => i ? Math.log(c) - Math.log(B.c[i - 1]) : NaN);
      cache.r1 = r1;
      cache.vol = ewmStd(r1, 60, 60).map(v => Number.isNaN(v) ? NaN : Math.max(v, VOL_FLOOR));
      cache.ema15 = ewmMean(B.c, 15); cache.ema60 = ewmMean(B.c, 60);
      cache.n = n; cache.last = B.t[n - 1];
    }
    const {r1} = cache, vol = cache.vol[t], c = B.c[t], h = B.h, l = B.l, o = B.o, v = B.v;
    const F = {};
    F.log_vol = Math.log(vol);
    for (const k of [1, 3, 5, 15, 30, 60, 240, 1440]) F["mom_" + k] = t - k >= 0 ? Math.log(c / B.c[t - k]) / (vol * Math.sqrt(k)) : NaN;
    F.ema_gap = Math.log(cache.ema15[t] / cache.ema60[t]) / vol;
    const R = i => r1[i];
    for (const k of [15, 60, 240]) F["rv_" + k] = rstd(R, t - k + 1, t) / vol;
    F.park_15 = Math.sqrt(rmean(i => Math.log(h[i] / l[i]) ** 2, t - 14, t) / (4 * LN2)) / vol;
    F.rv_ratio = rstd(R, t - 14, t) / Math.max(rstd(R, t - 1439, t), VOL_FLOOR);
    const lv = i => Math.log1p(v[i]);
    F.vz_1 = lv(t) - rmean(lv, t - 59, t);
    F.vz_15 = rmean(lv, t - 14, t) - rmean(lv, t - 1439, t);
    const clv = i => { const s = h[i] - l[i]; return s > 0 ? ((c_(i) - l[i]) - (h[i] - c_(i))) / s : 0; };
    const c_ = i => B.c[i];
    for (const k of [5, 15, 60]) { const sv = rsum(i => v[i], t - k + 1, t); F["flow_" + k] = sv === 0 ? NaN : rsum(i => clv(i) * v[i], t - k + 1, t) / sv; }
    F.stale_60 = rmean(i => B.stale[i] ? 1 : 0, t - 59, t);
    const upw = i => { const s = h[i] - l[i]; return s > 0 ? (h[i] - Math.max(o[i], c_(i))) / s : 0; };
    const low = i => { const s = h[i] - l[i]; return s > 0 ? (Math.min(o[i], c_(i)) - l[i]) / s : 0; };
    F.upper_wick = upw(t); F.lower_wick = low(t);
    { const s = h[t] - l[t]; F.body = s > 0 ? (c - o[t]) / s : 0; }
    const vw = i => { const m = rmean(j => v[j], i - 59, i); const x = m === 0 ? NaN : v[i] / m; return Number.isNaN(x) ? 0 : x; };
    F.wick_bias_5 = rsum(i => (low(i) - upw(i)) * vw(i), t - 4, t);
    for (const k of [15, 60, 240, 1440]) {
      const hm = rmax(h, t - k + 1, t), lm = rmin(l, t - k + 1, t);
      F["to_res_" + k] = Math.log(hm / c) / (vol * Math.sqrt(k));
      F["to_sup_" + k] = Math.log(c / lm) / (vol * Math.sqrt(k));
      F["range_pos_" + k] = hm - lm === 0 ? 0.5 : (Number.isNaN(hm) ? 0.5 : (c - lm) / (hm - lm));
    }
    const tol = c * vol;
    for (const k of [60, 240]) {
      const hm = rmax(h, t - k + 1, t), lm = rmin(l, t - k + 1, t);
      let rt = 0, st = 0;
      for (let j = t - k + 1; j <= t; j++) { if (h[j] >= hm - tol) rt++; if (l[j] <= lm + tol) st++; }
      F["res_touch_" + k] = rt; F["sup_touch_" + k] = st;
      let ru = 0, rd = 0;
      for (let i = t - 4; i <= t; i++) {
        const rp = rmax(h, i - k, i - 1), sp = rmin(l, i - k, i - 1);
        if (h[i] > rp && c_(i) < rp) ru++;
        if (l[i] < sp && c_(i) > sp) rd++;
      }
      F["rej_res_" + k] = ru; F["rej_sup_" + k] = rd;
      const rOld = rmax(h, t - k - 14, t - 15), sOld = rmin(l, t - k - 14, t - 15);
      const bu = rmax(B.c, t - 14, t) > rOld, bd = rmin(B.c, t - 14, t) < sOld;
      F["fail_bo_up_" + k] = bu && c < rOld ? 1 : 0; F["fail_bo_dn_" + k] = bd && c > sOld ? 1 : 0;
      F["bo_up_" + k] = bu && c >= rOld ? 1 : 0; F["bo_dn_" + k] = bd && c <= sOld ? 1 : 0;
    }
    const q = c / 1000, fl = Math.floor(q), fr = q - fl;  // numpy rounds half to even
    const near = (fr === 0.5 ? (fl % 2 === 0 ? fl : fl + 1) : Math.round(q)) * 1000;
    F.round_1000 = Math.max(-50, Math.min(50, (c - near) / (c * vol)));
    const d = new Date(B.t[t] + MIN), hr = d.getUTCHours() + d.getUTCMinutes() / 60;
    F.hour_sin = Math.sin(2 * Math.PI * hr / 24); F.hour_cos = Math.cos(2 * Math.PI * hr / 24);
    F.weekend = (d.getUTCDay() === 0 || d.getUTCDay() === 6) ? 1 : 0;
    return {vol, F};
  }

  /**
   * Feature row for the window opening at T (ms) with k completed minutes.
   * Requires the last bar to be the as-of bar (open time T + (k-1) min).
   */
  function decisionRow(B, T, k, strike, cache = {}) {
    const n = B.t.length, a = n - 1;
    if (B.t[a] !== T + (k - 1) * MIN) return {error: "as-of bar not available yet"};
    const p0 = a - k + 1; // index of bar T (== n when k == 0)
    if (p0 - 61 < WARMUP) return {error: "need more history"};
    const {vol, F} = minuteFeatures(B, a, cache);
    const sig = f32(vol);
    const K = strike || avgPx(B, p0 - 1);
    const rv = Math.max(14 - k, 0) + 1 / 3;
    F.dist_raw = Math.log(B.c[a] / K) / sig;
    F.z = F.dist_raw / Math.sqrt(rv);
    F.z_avg = Math.log(avgPx(B, a) / K) / sig / Math.sqrt(rv);
    F.base_logit = Math.max(-30, Math.min(30, logNdtr(F.z) - logNdtr(-F.z)));
    F.k = k;
    if (k === 0) { F.int_hi = 0; F.int_lo = 0; F.int_frac_above = 0.5; }
    else {
      let hi = -Infinity, lo = Infinity, ab = 0;
      for (let j = p0; j < p0 + k; j++) { hi = Math.max(hi, B.h[j]); lo = Math.min(lo, B.l[j]); ab += B.c[j] >= K ? 1 : 0; }
      F.int_hi = Math.log(hi / K) / sig; F.int_lo = Math.log(lo / K) / sig; F.int_frac_above = ab / k;
    }
    F.prev_int_1 = Math.log(avgPx(B, p0 - 1) / avgPx(B, p0 - 16)) / (sig * Math.sqrt(15));
    F.prev_int_4 = Math.log(avgPx(B, p0 - 1) / avgPx(B, p0 - 61)) / (sig * Math.sqrt(60));
    const row = {};
    for (const key in F) { const x = F[key]; row[key] = Number.isFinite(x) ? f32(x) : 0; }
    return {row, strike: K, vol, p_base: ndtr(F.z)};
  }

  function predict(model, row) {
    const x = model.features.map(f => row[f]);
    if (model.kind === "hgb") {
      let s = model.init;
      for (const tr of model.trees) {
        let i = 0;
        while (!tr[i][4]) { const nd = tr[i], v = x[nd[0]]; i = Number.isNaN(v) ? (nd[6] ? nd[2] : nd[3]) : (v <= nd[1] ? nd[2] : nd[3]); }
        s += tr[i][5];
      }
      return sigmoid(s);
    }
    let s = model.intercept;
    for (let j = 0; j < x.length; j++) s += model.coef[j] * (x[j] - model.mean[j]) / model.scale[j];
    return sigmoid(s);
  }
  function baseline(model, row, k) {
    const per = model.baseline.per_k, keys = Object.keys(per).map(Number);
    const kk = keys.includes(k) ? k : keys.reduce((a, b) => Math.abs(b - k) < Math.abs(a - k) ? b : a);
    const m = per[String(kk)];
    return sigmoid(m.intercept + model.baseline.cols.reduce((s, c, j) => s + m.coef[j] * row[c], 0));
  }

  /** Live random-walk fair value every second.
   *  tMin = minutes since window open (fractional). In the final minute, finalAvgSoFar
   *  is the running average of prices since minute 14 began. */
  function liveFair(price, strike, vol, tMin, finalAvgSoFar) {
    if (tMin < 14) {
      const z = Math.log(price / strike) / (vol * Math.sqrt(14 - tMin + 1 / 3));
      return ndtr(z);
    }
    const done = Math.min(Math.max(tMin - 14, 0), 1), left = 1 - done;
    const expAvg = (finalAvgSoFar ?? price) * done + price * left;
    if (left <= 1e-6) return expAvg >= strike ? 1 : 0;
    const z = Math.log(expAvg / strike) / (vol * Math.sqrt(left ** 3 / 3));
    return ndtr(z);
  }

  function takerFee(p) { return Math.ceil(Math.round(0.07 * p * (1 - p) * 100 * 1e9) / 1e9) / 100; }

  /** Latest EWMA volatility (per minute) for the bars, same definition as the model. */
  function volNow(B) {
    const r1 = B.c.map((c, i) => i ? Math.log(c) - Math.log(B.c[i - 1]) : NaN);
    const v = ewmStd(r1, 60, 60)[r1.length - 1];
    return Number.isNaN(v) ? NaN : Math.max(v, VOL_FLOOR);
  }
  /** Bars up to and including index i (a view for computing an earlier decision). */
  function sliceBars(B, i) {
    const o = {};
    for (const k in B) o[k] = B[k].slice(0, i + 1);
    return o;
  }
  /** Short-term volatility vs the last day: std of 1-min returns over 15 min / over 1440 min. */
  function volRatio(B) {
    const n = B.c.length, r = i => Math.log(B.c[i] / B.c[i - 1]);
    if (n < 1442) return NaN;
    return rstd(r, n - 15, n - 1) / Math.max(rstd(r, n - 1440, n - 1), VOL_FLOOR);
  }
  /** All per-minute features for the latest completed bar (for the Market read panel). */
  // Scalp-lab rule check at one minute close (mirrors btc15m/scalplab.entry_mask + simulate's side order).
  // F: minute features at that close; askUp = Yes ask, askDn = No ask; j = minutes since the open.
  function scalpEntry(spec, F, askUp, askDn, j, kd2Up) {  // kd2Up: Yes mid change over the last 2 minutes
    if (j < spec.jmin || j > spec.jmax) return "";
    const ok = (up, ask) => {
      if (!Number.isFinite(ask) || !(ask >= spec.lo && ask <= spec.hi)) return false;
      const s = up ? 1 : -1, g = k => F[k];
      const mom = s * g("mom_" + spec.mom_k); if (!(mom >= spec.mom)) return false;
      const ema = s * g("ema_gap"); if (spec.ema === 1 && !(ema > 0)) return false; if (spec.ema === -1 && !(ema < 0)) return false;
      const t15 = s * g("mom_15"); if (spec.trend15 === 1 && !(t15 > 0.5)) return false; if (spec.trend15 === -1 && !(t15 < -0.5)) return false;
      if (spec.mom1 != null && !(s * g("mom_1") >= spec.mom1)) return false;
      const km = (spec.kmom || 0), kd = s * kd2Up;
      if (km === 1 && !(kd >= 0.02)) return false; if (km === -1 && !(kd <= -0.02)) return false;
      const vr = g("rv_ratio"); if ((spec.vol || 0) === 1 && !(vr >= 1.5)) return false; if ((spec.vol || 0) === -1 && !(vr <= 0.8)) return false;
      const behindRej = up ? g("rej_sup_60") : g("rej_res_60"), aheadRej = up ? g("rej_res_60") : g("rej_sup_60");
      const behindFb = up ? g("fail_bo_dn_60") : g("fail_bo_up_60"), room = up ? g("to_res_60") : g("to_sup_60");
      if (spec.pattern === "rej_behind" && !(behindRej >= 1)) return false;
      if (spec.pattern === "fb_behind" && !(behindFb >= 1)) return false;
      if (spec.pattern === "room" && !(room >= 0.5)) return false;
      if (spec.pattern === "no_rej_ahead" && !(aheadRej < 1)) return false;
      return true;
    };
    return ok(true, askUp) ? "UP" : ok(false, askDn) ? "DOWN" : "";
  }
  function featuresNow(B) { return minuteFeatures(B, B.c.length - 1, {}); }
  const api = {featuresNow, scalpEntry, normalizeBars, compositeRows, ewmStd, decisionRow, predict, baseline, liveFair, takerFee, logNdtr, ndtr, avgPx, volNow, sliceBars, volRatio, WARMUP, MIN};
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.GenesisEngine = api;
})(typeof window !== "undefined" ? window : globalThis);
