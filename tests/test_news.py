from btc15m import livecal

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Bitcoin surges past $60,000 as ETF inflows climb - Example News</title><link>https://example.com/a</link>
<pubDate>Wed, 02 Dec 2026 22:00:00 GMT</pubDate><source url="https://example.com">Example News</source></item>
<item><title>BTC slips after exchange outage - Other Wire</title><link>https://example.com/b</link>
<pubDate>Wed, 02 Dec 2026 23:00:00 GMT</pubDate><source url="https://other.com">Other Wire</source></item>
</channel></rss>"""


def test_parse_rss_and_scores():
    h = livecal.parse_rss(RSS)
    assert [x["source"] for x in h] == ["Other Wire", "Example News"]  # newest first
    assert h[0]["title"] == "BTC slips after exchange outage" and h[0]["score"] == -1
    assert h[1]["score"] == 1
