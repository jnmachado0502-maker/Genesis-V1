# Kalshi relay (optional, about 5 minutes, free)

Genesis can show Kalshi's **live order book, trade tape and real UP/DOWN prices**, but Kalshi's API
doesn't let web pages read it directly (no CORS headers). This tiny relay forwards Kalshi's *public*
market data to your Genesis page. It is read-only: no API keys, no orders, no account access, nothing
stored, and it only answers for the BTC 15-minute series (KXBTC15M).

## Set it up

1. Make a free account at **dash.cloudflare.com** (the free plan allows 100,000 requests a day;
   one open Genesis tab uses about 50,000).
2. In the dashboard: **Compute (Workers) → Workers & Pages → Create → Create Worker** (start from "Hello World").
   Name it `genesis-relay`, then **Deploy**.
3. Click **Edit code**, delete everything, paste the whole of [`kalshi-relay.js`](kalshi-relay.js),
   then **Deploy** again.
4. Copy the worker address, e.g. `https://genesis-relay.yourname.workers.dev`. Opening it should say
   "Genesis Kalshi relay: OK".
5. In Genesis: **Order book & tape → Kalshi**, paste the address, **Save**. It's remembered in that browser.
   To make it work on every device, put the address in [`docs/config.json`](../docs/config.json) as
   `"kalshi_relay"` (or ask Claude to do it).

When the relay is connected, the page uses Kalshi's real prices everywhere: the reading strip, the
What to do box (ENTER / DON'T ENTER against real asks), the cash-out monitor and the order-flow meter.
