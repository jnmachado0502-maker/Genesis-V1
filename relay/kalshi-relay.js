// Genesis Kalshi relay: a tiny Cloudflare Worker that lets the Genesis web page read Kalshi's PUBLIC
// market data (markets, order book, trades) for the KXBTC15M series. Browsers can't call Kalshi's API
// directly because Kalshi doesn't send CORS headers; this worker forwards the same request and adds them.
//
// Read-only by design: GET only, an allow-list of public paths, KXBTC15M tickers only, no API keys,
// no order endpoints, nothing stored. Responses are cached for 1 second so many viewers share one call.
const UPSTREAM = "https://api.elections.kalshi.com/trade-api/v2/";
const TICKER = /^KXBTC15M-[A-Z0-9-]+$/;

function allowed(path, q) {
  if (path === "markets") return q.get("series_ticker") === "KXBTC15M";
  if (path === "markets/trades") return TICKER.test(q.get("ticker") || "");
  const m = /^markets\/([A-Z0-9-]+)(\/orderbook)?$/.exec(path);
  return !!(m && TICKER.test(m[1]));
}

export default {
  async fetch(request, env, ctx) {
    const cors = {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
    };
    if (request.method === "OPTIONS") return new Response(null, {headers: cors});
    if (request.method !== "GET") return new Response("GET only", {status: 405, headers: cors});
    const url = new URL(request.url);
    const path = url.pathname.replace(/^\/+|\/+$/g, "");
    if (path === "") return new Response("Genesis Kalshi relay: OK", {headers: cors});
    if (!allowed(path, url.searchParams)) return new Response("not allowed", {status: 403, headers: cors});
    const upstream = UPSTREAM + path + url.search;
    const cache = caches.default, key = new Request(upstream);
    let res = await cache.match(key);
    if (!res) {
      const r = await fetch(upstream, {headers: {accept: "application/json"}});
      res = new Response(r.body, r);
      res.headers.set("Cache-Control", "public, max-age=1");
      if (r.ok) ctx.waitUntil(cache.put(key, res.clone()));
    }
    const out = new Response(res.body, res);
    for (const [k, v] of Object.entries(cors)) out.headers.set(k, v);
    return out;
  },
};
