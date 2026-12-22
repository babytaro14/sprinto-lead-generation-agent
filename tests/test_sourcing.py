"""Sourcing: the ET Entrepreneur feed, feed-title decoding, multi-company headlines, and robots.txt for Tech.eu.
Offline: synthetic feed XML and robots bodies, temporary database; nothing is fetched."""
from leadengine import config, db, fetch, ingest

ET_LIKE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Funding</title>
<item><title>India&amp;#039;s deep tech firms raise record $3.1 billion in 2026: Tracxn</title>
  <link>https://news.example/a</link><guid>a</guid><pubDate>Mon, 21 Dec 2026 06:00:00 +0530</pubDate></item>
<item><title>Acmeflow raises $12 mn series A funding led by Example Ventures</title>
  <link>https://news.example/b</link><guid>b</guid><pubDate>Mon, 21 Dec 2026 07:00:00 +0530</pubDate></item>
<item><title>Kitebox raises $5 mn pre-series A funding led by Example Capital</title>
  <link>https://news.example/c</link><guid>c</guid><pubDate>Mon, 21 Dec 2026 08:00:00 +0530</pubDate></item>
</channel></rss>"""

TECH_EU_ROBOTS = ("User-agent: *\nDisallow: /search/\nDisallow: /feed/\n\n# Allow AI crawlers\n\n"
                  "User-agent: GPTBot\nAllow: /\n\nUser-agent: ClaudeBot\nAllow: /\n")


def test_et_entrepreneur_feed_is_configured_once_and_tech_eu_crunchbase_stay():
    urls = list(ingest.NEWS_FEEDS.values())
    assert urls.count("https://entrepreneur.economictimes.indiatimes.com/rss/funding") == 1
    assert "https://tech.eu/feed/" in urls and "https://news.crunchbase.com/feed/" in urls
    assert len(urls) == len(set(urls))


def test_feed_titles_are_decoded_and_parsed():
    items = ingest.parse_feed(ET_LIKE)
    assert items[0]["title"].startswith("India's deep tech firms")          # no literal &#039;
    assert ingest.company_name_from_title(items[0]["title"]) is None       # a market report, not a company
    assert ingest.company_name_from_title(items[1]["title"]) == "Acmeflow"
    assert ingest.stage_from_title(items[1]["title"]) == "Series A"
    assert ingest.stage_from_title(items[2]["title"]) == "Seed"             # pre-Series A is not Series A


def test_valuation_clause_does_not_steal_the_raise():
    """Run 6: 'Ramp' was taken from this headline, and given Mnzil's Series B; no website could match."""
    t = "Beirut-born founder's Ramp hits $78B valuation, Mnzil raises $61.4M Series B"
    assert ingest.company_name_from_title(t) == "Mnzil"
    assert ingest.stage_in_same_clause(t, "Mnzil")
    assert ingest.company_name_from_title("Ramp hits $32B valuation") is None
    assert ingest.company_name_from_title("Startup hits unicorn status after $200M Series C") is None


def test_unchanged_name_rules():
    assert ingest.company_name_from_title("Acme, the Berlin AI startup, raises $10M Series A") == "Acme"
    assert ingest.company_name_from_title("Acme hits $10M ARR, raises $20M Series A") == "Acme"
    assert ingest.company_name_from_title("Axis raises $34.5m Series A led by EBRD") == "Axis"


def test_roundup_headlines_are_recognised_not_taken_as_one_company():
    t = "The Week's 10 Biggest Funding Rounds: Databricks, Ramp Lead A Robust Pre-Holiday Lineup"
    assert ingest.ROUNDUP_TITLE.search(t) and ingest.company_name_from_title(t) is None


def test_tech_eu_robots_disallows_this_crawler(conn):
    """tech.eu allows only named AI crawlers on /feed/; this engine's user agent must stay out."""
    conn.execute("INSERT OR REPLACE INTO robots_cache(host, rule, body, fetched_at) VALUES (?,?,?,?)",
                 ("tech.eu", "parsed", TECH_EU_ROBOTS, db.now()))
    assert "ClaudeBot" not in config.USER_AGENT and "GPTBot" not in config.USER_AGENT
    assert fetch.robots_allows(conn, "https://tech.eu/feed/", http=None) is False
    assert ingest.read_feed(conn, "https://tech.eu/feed/") == []
