#!/usr/bin/env python3
"""Collect English financial news from public RSS feeds (Alpha Vantage replacement).

Alpha Vantage ingestion was stopped (too expensive). This collector gathers the
same kind of articles for free from the RSS feeds of the publishers AV used most
(MarketBeat, Yahoo Finance, Simply Wall St, Stock Titan, ...). Only the feeds are
read: article pages are never fetched.

Articles are saved in the AV NEWS_SENTIMENT shape used by italian_news_collector.py,
WITHOUT sentiment (ticker_sentiment empty, score NULL): the local scorer fills
those in later. Tickers found in the feed (query ticker, URL path, categories,
"(NASDAQ: XYZ)" patterns) go into topics as candidate_ticker:<T> hints for it.
Feeds that publish only titles are kept but tagged with topic "rss_title_only".

Short descriptions (< 300 chars) of NEW articles are replaced by the first ~500
chars of the article text, read with trafilatura (topic "summary_from_page").
robots.txt is respected and sites answering 401/403 are skipped; at most
--max-page-fetches pages per run.

Where articles go: the Postgres table articles_unscored (waiting room), never
`articles`. The scorer reads them from there and writes the scored version into
`articles`, so `articles` (dashboard, views, archive_job) only holds scored rows.
URLs already in either table are skipped.

Per-ticker Yahoo feeds: every ticker in `companies` is covered, with an adaptive
schedule (table rss_ticker_schedule). Yahoo keeps ~20 headlines per ticker, so
after each poll the next one is planned before the feed can roll over:
    interval = 0.5 * 20 / (headlines per hour)   clamped to [1h, 72h]
A busy large cap is re-polled every few hours, a quiet small cap every 3 days.
Each run polls the most overdue tickers (never-polled ones in random order),
up to --max-ticker-requests.

Usage:
    python english_news_collector.py                     # Postgres (DATABASE_URL)
    python english_news_collector.py --dry-run           # local DuckDB, no Postgres
    python english_news_collector.py --feeds marketbeat,yahoo --max-ticker-requests 50 --dry-run
    python english_news_collector.py --tickers AAPL,MSFT --dry-run   # force these tickers

--dry-run stores everything (articles_unscored, rss_ticker_schedule, runs log) in a
local DuckDB file (default output/rss_en_test.duckdb, git-ignored) and reads the
ticker list from the app's public /api/companies endpoint.
"""
import argparse
import html
import json
import logging
import os
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import requests
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("english_news_collector")

PROVIDER = "rss_en"
APP_URL = "https://dollarpunk-26786f215068.herokuapp.com"
HEADERS = {"User-Agent": f"Mozilla/5.0 (compatible; DollarPunkBot/1.0; +{APP_URL})"}
ATOM_NS = "{http://www.w3.org/2005/Atom}"
MEDIA_NS = "{http://search.yahoo.com/mrss/}"
TAG_RE = re.compile(r"<[^>]+>")
SUMMARY_MAX = 500  # AV summaries averaged ~440 chars; Benzinga ships full text.

# Feed verificati il 2026-12-06. key -> (source, url, title_only)
DEFAULT_FEEDS = {
    "marketbeat": ("MarketBeat", "https://www.marketbeat.com/feed/", False),
    "simplywallst": ("Simply Wall St", "https://simplywall.st/news/rss", False),
    "prnewswire": ("PR Newswire", "https://www.prnewswire.com/rss/news-releases-list.rss", False),
    "prnewswire_fin": ("PR Newswire", "https://www.prnewswire.com/rss/financial-services-latest-news/financial-services-latest-news-list.rss", False),
    "benzinga": ("Benzinga", "https://www.benzinga.com/feed", False),
    "globeandmail_business": ("The Globe and Mail", "https://www.theglobeandmail.com/arc/outboundfeeds/rss/category/business/", False),
    "globeandmail_investing": ("The Globe and Mail", "https://www.theglobeandmail.com/arc/outboundfeeds/rss/category/investing/", False),
    "marketwatch_top": ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", False),
    # Solo titolo: nessuna descrizione nel feed.
    "stocktitan": ("Stock Titan", "https://www.stocktitan.net/rss", True),
    "investing_stocks": ("Investing.com", "https://www.investing.com/rss/news_25.rss", True),
    "investing_all": ("Investing.com", "https://www.investing.com/rss/news.rss", True),
    "seekingalpha_news": ("Seeking Alpha", "https://seekingalpha.com/market_currents.xml", True),
}

# Yahoo per ticker: una richiesta per ticker (una query multi-ticker non da' piu' articoli).
YAHOO_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline?s={t}&region=US&lang=en-US"
YAHOO_CAPACITY = 20          # titoli tenuti dal feed per ticker
MIN_INTERVAL_H = 1.0
MAX_INTERVAL_H = 72.0
ERROR_RETRY_H = 6.0
DEFAULT_TICKER_BUDGET = 400  # richieste Yahoo per giro (job orario)
# Nasdaq (rssoutbound) escluso: il 2026-12-06 ha rifiutato tutte le richieste del bot (reset/timeout).

# Yahoo rimanda all'editore originale: il dominio diventa la `source`, con i nomi AV.
DOMAIN_SOURCES = {
    "finance.yahoo.com": "Yahoo Finance", "uk.finance.yahoo.com": "Yahoo Finance UK",
    "ca.finance.yahoo.com": "Yahoo! Finance Canada", "sg.finance.yahoo.com": "Yahoo Finance Singapore",
    "www.zacks.com": "Zacks Commentary", "simplywall.st": "Simply Wall Street",
    "www.fool.com": "Motley Fool", "www.thestreet.com": "TheStreet",
    "www.investors.com": "Investor's Business Daily", "www.barrons.com": "Barron's",
    "www.marketwatch.com": "MarketWatch", "www.benzinga.com": "Benzinga",
    "www.gurufocus.com": "GuruFocus", "www.marketbeat.com": "MarketBeat",
    "www.globenewswire.com": "GlobeNewswire", "www.prnewswire.com": "PR Newswire",
    "www.businesswire.com": "Business Wire", "www.investing.com": "Investing.com",
    "www.insidermonkey.com": "Insider Monkey", "www.reuters.com": "Reuters",
    "www.bloomberg.com": "Bloomberg", "www.cnbc.com": "CNBC", "seekingalpha.com": "Seeking Alpha",
    "www.nasdaq.com": "Nasdaq", "www.tipranks.com": "TipRanks", "www.247wallst.com": "24/7 Wall St.",
    "247wallst.com": "24/7 Wall St.", "www.tikr.com": "TIKR", "www.trefis.com": "Trefis",
    "www.barchart.com": "Barchart", "stocktwits.com": "Stocktwits", "decrypt.co": "Decrypt",
}

EXCHANGE_TICKER_RE = re.compile(
    r"\((?:NYSE|NASDAQ|Nasdaq|NYSEAMERICAN|NYSE American|AMEX|OTC|OTCQX|OTCQB|TSX|TSXV|CBOE)\s*:\s*([A-Z][A-Z0-9.\-]{0,9})\)"
)
STOCKTITAN_PATH_RE = re.compile(r"/news/([A-Z0-9.\-]{1,10})/")
TRACKING_PARAMS = {".tsrc", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "feed_item_type"}
def _clean(text):
    """Strip HTML tags and collapse whitespace from feed fields."""
    if not text:
        return ""
    text = html.unescape(TAG_RE.sub(" ", text))
    return re.sub(r"\s+", " ", text).strip()


def _truncate(text, limit=SUMMARY_MAX):
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + "..."


def _normalize_url(url):
    """Drop tracking params so the same article from two feeds dedups on URL."""
    parts = urlparse(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in TRACKING_PARAMS]
    return urlunparse(parts._replace(query=urlencode(query), fragment=""))


def _parse_pubdate(item):
    """Return the item timestamp in Alpha Vantage format (YYYYMMDDTHHMMSS, UTC) or None."""
    raw = (
        item.findtext("pubDate")
        or item.findtext(f"{ATOM_NS}published")
        or item.findtext(f"{ATOM_NS}updated")
        or item.findtext("{http://purl.org/dc/elements/1.1/}date")
    )
    if not raw:
        return None
    raw = raw.strip()
    try:
        dt = parsedate_to_datetime(raw)
    except (ValueError, TypeError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:  # Investing.com/Nasdaq: assume UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")


def _banner(item):
    for tag in (f"{MEDIA_NS}content", f"{MEDIA_NS}thumbnail", "enclosure"):
        el = item.find(tag)
        if el is not None and el.get("url"):
            return el.get("url")
    return ""


def _item_tickers(item, link, title, summary, query_ticker=None):
    tickers = set()
    if query_ticker:
        tickers.add(query_ticker)
    tickers.update(EXCHANGE_TICKER_RE.findall(f"{title} {summary}"))
    m = STOCKTITAN_PATH_RE.search(urlparse(link).path) if "stocktitan.net" in link else None
    if m:
        tickers.add(m.group(1))
    for cat in item.findall("category"):  # Seeking Alpha: <category domain=".../symbol/CLX">
        if "/symbol/" in (cat.get("domain") or ""):
            tickers.add(cat.get("domain").rsplit("/", 1)[-1].upper())
    for el in item.iter():  # Nasdaq: <nasdaq:tickers>AAPL,MSFT</nasdaq:tickers>
        if el.tag.endswith("}tickers") and el.text:
            tickers.update(t.strip().upper() for t in el.text.split(",") if t.strip())
    return sorted(tickers)


def parse_feed(source_name, content, feed_key, title_only=False, query_ticker=None, source_from_domain=False):
    """Parse an RSS 2.0 or Atom feed into Alpha Vantage-shaped article dicts."""
    root = ET.fromstring(content)
    items = root.findall(".//item") or root.findall(f".//{ATOM_NS}entry")
    articles = []
    for item in items:
        link = item.findtext("link")
        if not link:  # Atom: <link href="..."/>
            link_el = item.find(f"{ATOM_NS}link")
            link = link_el.get("href") if link_el is not None else None
        link = _normalize_url(link or "")
        title = _clean(item.findtext("title") or item.findtext(f"{ATOM_NS}title"))
        if not link or not title:
            continue
        if source_name == "Stock Titan":  # "... | INFQ Stock News"
            title = re.sub(r"\s*\|\s*[A-Z0-9.\-]+ Stock News$", "", title)
        summary = "" if title_only else _truncate(_clean(
            item.findtext("description") or item.findtext(f"{ATOM_NS}summary") or ""
        ))
        domain = urlparse(link).netloc
        source = DOMAIN_SOURCES.get(domain, domain) if source_from_domain else source_name
        tickers = _item_tickers(item, link, title, summary, query_ticker)
        topics = [{"topic": f"candidate_ticker:{t}", "relevance_score": "1.0"} for t in tickers]
        if title_only or not summary:
            topics.append({"topic": "rss_title_only", "relevance_score": "1.0"})
        articles.append({
            "url": link,
            "title": title,
            "source": source,
            "time_published": _parse_pubdate(item),
            "summary": summary,
            "overall_sentiment_score": None,
            "overall_sentiment_label": "",
            # Nessuno scoring qui: lo fa lo scorer locale (ml/).
            "ticker_sentiment": [],
            "topics": topics,
            "banner_image": _banner(item),
            "source_domain": domain,
            "provider": PROVIDER,
            "full_text": None,  # testo completo dalla pagina (enrich_articles)
            "_feed": feed_key,
        })
    return articles


# ---------------------------------------------------------------- storage helpers

class Store:
    """Run the same SQL on Postgres (psycopg2, %s) and DuckDB (?)."""

    def __init__(self, conn, duck=False):
        self.conn, self.duck = conn, duck

    def execute(self, sql, params=()):
        if self.duck:
            return self.conn.execute(sql.replace("%s", "?"), params)
        cur = self.conn.cursor()
        cur.execute(sql, params)
        return cur

    def executemany(self, sql, rows):
        if not rows:
            return
        if self.duck:
            self.conn.executemany(sql.replace("%s", "?"), rows)
        else:
            with self.conn.cursor() as cur:
                cur.executemany(sql, rows)

    def commit(self):
        if not self.duck:
            self.conn.commit()


# ---------------------------------------------------------------- static feeds

def fetch_static(session, feed_keys):
    """Fetch the general feeds; a broken feed is logged and skipped."""
    articles, per_feed = [], {}
    for key in feed_keys:
        source, url, title_only = DEFAULT_FEEDS[key]
        stats = per_feed[key] = {"requests": 1, "errors": 0, "items": 0, "error": ""}
        try:
            resp = session.get(url, timeout=20)
            resp.raise_for_status()
            parsed = parse_feed(source, resp.content, key, title_only)
            stats["items"] = len(parsed)
            articles.extend(parsed)
        except Exception as e:
            stats["errors"] = 1
            stats["error"] = f"{type(e).__name__}: {e}"[:200]
            logger.warning("[%s] feed non disponibile: %s", key, stats["error"])
    return articles, per_feed


# ---------------------------------------------------------------- Yahoo per-ticker schedule

SCHEDULE_DDL = """
CREATE TABLE IF NOT EXISTS rss_ticker_schedule (
    ticker TEXT PRIMARY KEY,
    next_poll_at TIMESTAMP NOT NULL,
    last_polled_at TIMESTAMP,
    last_items INTEGER,
    interval_hours DOUBLE PRECISION,
    consecutive_errors INTEGER DEFAULT 0
)
"""
SCHEDULE_UPSERT = """
INSERT INTO rss_ticker_schedule
    (ticker, next_poll_at, last_polled_at, last_items, interval_hours, consecutive_errors)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (ticker) DO UPDATE SET
    next_poll_at = EXCLUDED.next_poll_at,
    last_polled_at = EXCLUDED.last_polled_at,
    last_items = COALESCE(EXCLUDED.last_items, rss_ticker_schedule.last_items),
    interval_hours = EXCLUDED.interval_hours,
    consecutive_errors = EXCLUDED.consecutive_errors
"""


def load_companies(store):
    """[(ticker, market_cap)] from the companies table (Postgres) or the app's public API (dry run)."""
    if store and not store.duck:
        rows = store.execute(
            "SELECT ticker, COALESCE(market_cap, 0) FROM companies WHERE ticker IS NOT NULL AND ticker <> ''"
        ).fetchall()
        return [(t.strip().upper(), float(m)) for t, m in rows]
    companies, offset = [], 0
    while True:
        resp = requests.get(f"{APP_URL}/api/companies", params={"limit": 5000, "offset": offset},
                            headers=HEADERS, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        companies += [(c["ticker"].strip().upper(), float(c.get("market_cap") or 0))
                      for c in data["companies"] if c.get("ticker")]
        offset += 5000
        if offset >= data.get("total", 0) or not data["companies"]:
            return companies


def load_schedule(store):
    store.execute(SCHEDULE_DDL)
    store.commit()
    rows = store.execute("SELECT ticker, next_poll_at, consecutive_errors FROM rss_ticker_schedule").fetchall()
    return {t: (n, e or 0) for t, n, e in rows}


def pick_due(companies, schedule, now, budget, rng=random):
    """Most overdue first; ties (e.g. never-polled tickers, due "now") in random order.

    Random ties spread the first full pass over all company sizes instead of
    doing every large cap first and reaching small caps only a day later.
    """
    due = []
    for ticker in dict(companies):
        next_poll = schedule.get(ticker, (now, 0))[0]
        if next_poll <= now:
            due.append((next_poll, rng.random(), ticker))
    due.sort()
    return [t for _, _, t in due[:budget]], len(due)


def next_interval_hours(published, now):
    """Poll again before Yahoo's ~20-headline window can roll over."""
    times = [t for t in published if t]
    if not times:
        return MAX_INTERVAL_H
    window_h = max((now - min(times)).total_seconds() / 3600, MIN_INTERVAL_H)
    rate = len(times) / window_h  # headlines per hour
    return min(max(0.5 * YAHOO_CAPACITY / rate, MIN_INTERVAL_H), MAX_INTERVAL_H)


def fetch_yahoo(session, tickers, schedule, now, delay=0.5):
    """Poll Yahoo for each ticker. Returns (articles, stats, schedule rows to upsert)."""
    articles, updates = [], []
    stats = {"requests": 0, "errors": 0, "items": 0, "error": ""}
    for ticker in tickers:
        stats["requests"] += 1
        prev_errors = schedule.get(ticker, (None, 0))[1]
        try:
            resp = session.get(YAHOO_URL.format(t=quote(ticker.replace(".", "-"))), timeout=20)
            if resp.status_code == 429:
                stats["errors"] += 1
                stats["error"] = "429 Too Many Requests: stop Yahoo per questo giro"
                logger.warning("[yahoo] %s", stats["error"])
                break  # i ticker restanti restano in coda per il prossimo giro
            resp.raise_for_status()
            parsed = parse_feed("Yahoo Finance", resp.content, "yahoo", query_ticker=ticker, source_from_domain=True)
            published = [datetime.strptime(a["time_published"], "%Y%m%dT%H%M%S")
                         for a in parsed if a["time_published"]]
            hours = next_interval_hours(published, now)
            stats["items"] += len(parsed)
            articles.extend(parsed)
            updates.append((ticker, now + timedelta(hours=hours), now, len(parsed), hours, 0))
        except Exception as e:
            stats["errors"] += 1
            stats["error"] = f"{ticker}: {type(e).__name__}: {e}"[:200]
            logger.warning("[yahoo:%s] errore: %s", ticker, e)
            # Errori ripetuti (simbolo inesistente, ecc.): ritenta sempre più di rado.
            hours = min(ERROR_RETRY_H * (2 ** prev_errors), MAX_INTERVAL_H)
            updates.append((ticker, now + timedelta(hours=hours), now, None, hours, prev_errors + 1))
        time.sleep(delay)
    return articles, stats, updates


def _dedup(articles):
    """Same URL from several feeds: keep the first, merge candidate tickers."""
    by_url = {}
    for a in articles:
        if a["url"] not in by_url:
            by_url[a["url"]] = a
            continue
        kept = by_url[a["url"]]
        seen = {t["topic"] for t in kept["topics"]}
        kept["topics"] += [t for t in a["topics"] if t["topic"] not in seen and t["topic"] != "rss_title_only"]
        if not kept["summary"] and a["summary"]:
            kept["summary"] = a["summary"]
            kept["topics"] = [t for t in kept["topics"] if t["topic"] != "rss_title_only"]
    return list(by_url.values())


# ---------------------------------------------------------------- Postgres

UNSCORED_DDL = """
CREATE TABLE IF NOT EXISTS articles_unscored (
    id SERIAL PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    source TEXT,
    time_published TIMESTAMP,
    summary TEXT,
    overall_sentiment_score NUMERIC(5, 4),
    overall_sentiment_label TEXT,
    ticker_sentiment JSONB,
    topics JSONB,
    banner_image TEXT,
    source_domain TEXT,
    provider TEXT,
    full_text TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE articles_unscored ADD COLUMN IF NOT EXISTS full_text TEXT;
CREATE INDEX IF NOT EXISTS idx_articles_unscored_time_published ON articles_unscored(time_published);
"""


def save_unscored(conn, articles):
    """Insert into articles_unscored, skipping URLs already there or already scored in articles."""
    inserted, new_by_feed = 0, {}
    with conn.cursor() as cur:
        cur.execute(UNSCORED_DDL)
        for a in articles:
            tp = datetime.strptime(a["time_published"], "%Y%m%dT%H%M%S") if a["time_published"] else None
            cur.execute(
                """
                INSERT INTO articles_unscored (
                    url, title, source, time_published, summary,
                    overall_sentiment_score, overall_sentiment_label,
                    ticker_sentiment, topics, banner_image, source_domain, provider, full_text)
                SELECT %s, %s, %s, %s, %s, NULL, '', %s, %s, %s, %s, %s, %s
                WHERE NOT EXISTS (SELECT 1 FROM articles WHERE url = %s)
                ON CONFLICT (url) DO NOTHING
                """,
                (a["url"], a["title"], a["source"], tp, a["summary"],
                 json.dumps(a["ticker_sentiment"]), json.dumps(a["topics"]),
                 a["banner_image"], a["source_domain"], a["provider"], a.get("full_text"), a["url"]),
            )
            if cur.rowcount:
                inserted += 1
                new_by_feed[a["_feed"]] = new_by_feed.get(a["_feed"], 0) + 1
    conn.commit()
    return {"inserted": inserted, "skipped": len(articles) - inserted, "total": len(articles)}, new_by_feed


# ---------------------------------------------------------------- dry run (DuckDB)

def save_local(con, articles, per_feed, now):
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    if "articles" in tables and "articles_unscored" not in tables:  # file del primo giro
        con.execute("ALTER TABLE articles RENAME TO articles_unscored")
    con.execute("""
        CREATE TABLE IF NOT EXISTS articles_unscored (
            url VARCHAR PRIMARY KEY, title VARCHAR, source VARCHAR, time_published VARCHAR,
            summary VARCHAR, overall_sentiment_score DECIMAL(5,4), overall_sentiment_label VARCHAR,
            ticker_sentiment JSON, topics JSON, banner_image VARCHAR, source_domain VARCHAR,
            provider VARCHAR, feed VARCHAR, fetched_at TIMESTAMP)""")
    con.execute("ALTER TABLE articles_unscored ADD COLUMN IF NOT EXISTS full_text VARCHAR")
    con.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            run_at TIMESTAMP, feed VARCHAR, requests INT, errors INT, items INT, new_items INT, error VARCHAR)""")
    existing = {r[0] for r in con.execute("SELECT url FROM articles_unscored").fetchall()}
    new = [a for a in articles if a["url"] not in existing]
    if new:
        con.executemany(
            "INSERT INTO articles_unscored (url, title, source, time_published, summary, overall_sentiment_score, "
            "overall_sentiment_label, ticker_sentiment, topics, banner_image, source_domain, provider, feed, "
            "fetched_at, full_text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(a["url"], a["title"], a["source"], a["time_published"], a["summary"],
              a["overall_sentiment_score"], a["overall_sentiment_label"], json.dumps(a["ticker_sentiment"]),
              json.dumps(a["topics"]), a["banner_image"], a["source_domain"], a["provider"], a["_feed"], now,
              a.get("full_text"))
             for a in new],
        )
    new_by_feed = {}
    for a in new:
        new_by_feed[a["_feed"]] = new_by_feed.get(a["_feed"], 0) + 1
    con.executemany(
        "INSERT INTO runs VALUES (?,?,?,?,?,?,?)",
        [(now, k, s["requests"], s["errors"], s["items"], new_by_feed.get(k, 0), s["error"]) for k, s in per_feed.items()],
    )
    return {"inserted": len(new), "skipped": len(articles) - len(new), "total": len(articles)}, new_by_feed


def print_report(articles, per_feed, new_by_feed):
    print(f"\n{'feed':24}{'req':>6}{'err':>5}{'items':>7}{'new':>6}{'avg_len':>9}{'empty':>7}")
    for key, s in per_feed.items():
        arts = [a for a in articles if a["_feed"] == key]
        lens = [len(a["summary"]) for a in arts]
        avg = round(sum(lens) / len(lens)) if lens else 0
        print(f"{key:24}{s['requests']:6}{s['errors']:5}{s['items']:7}{new_by_feed.get(key, 0):6}"
              f"{avg:9}{sum(l == 0 for l in lens):7}")


# ---------------------------------------------------------------- page text (trafilatura)

ENRICH_BELOW = 300           # arricchisci solo articoli con descrizione del feed piu' corta di cosi'
DEFAULT_PAGE_BUDGET = 300    # pagine scaricate per giro (0 = disattivato)
PAGE_WORKERS = 6             # domini in parallelo
PER_DOMAIN_DELAY = 1.0       # secondi tra due pagine dello stesso dominio
ROBOTS_AGENT = "DollarPunkBot"


class _Robots:
    """robots.txt per dominio (cache in memoria per il giro), thread-safe."""

    def __init__(self):
        self._cache, self._lock = {}, threading.Lock()

    def allowed(self, url):
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            rp = self._cache.get(base)
        if rp is None:
            rp = RobotFileParser()
            try:
                resp = requests.get(base + "/robots.txt", headers=HEADERS, timeout=10)
                if resp.status_code in (401, 403):
                    rp.disallow_all = True
                elif resp.status_code >= 400:
                    rp.allow_all = True
                else:
                    rp.parse(resp.text.splitlines())
            except Exception:
                rp.allow_all = True
            with self._lock:
                self._cache[base] = rp
        return rp.can_fetch(ROBOTS_AGENT, url)


FULL_TEXT_MAX = 20000  # caratteri di testo completo salvati per articolo (limite spazio DB)


def page_text(url):
    """(full article text or None, HTTP status). Reads one page; honest UA."""
    import trafilatura

    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", "html"):
        return None, resp.status_code
    text = trafilatura.extract(resp.text, url=url, favor_precision=True,
                               include_comments=False, include_tables=False)
    if not text:
        return None, resp.status_code
    # paragraphs kept, whitespace inside them collapsed
    paras = [re.sub(r"\s+", " ", p).strip() for p in text.splitlines()]
    return "\n".join(p for p in paras if p)[:FULL_TEXT_MAX], resp.status_code


def enrich_articles(articles, budget=DEFAULT_PAGE_BUDGET, workers=PAGE_WORKERS, delay=PER_DOMAIN_DELAY):
    """Replace short feed descriptions with the start of the article text.

    Polite: one page at a time per domain with a pause, parallel only across
    domains; robots.txt respected; a domain answering 401/403/429 is skipped
    for the rest of the run. Enriched articles get topic summary_from_page.
    """
    from concurrent.futures import ThreadPoolExecutor

    stats = {"candidates": 0, "attempted": 0, "fetched": 0, "enriched": 0, "robots_blocked": 0,
             "refused": 0, "failed": 0}
    todo = [a for a in articles if len(a["summary"]) < ENRICH_BELOW
            and not any(t["topic"] in ("summary_from_page", "page_unavailable") for t in a["topics"])]
    stats["candidates"] = len(todo)
    todo = todo[:budget] if budget > 0 else []
    stats["attempted"] = len(todo)
    if not todo:
        return stats
    by_domain = {}
    for a in todo:
        by_domain.setdefault(urlparse(a["url"]).netloc, []).append(a)
    robots, lock = _Robots(), threading.Lock()

    def add(key, n=1):
        with lock:
            stats[key] += n

    def unavailable(a):  # permanent: never retried by the backfill
        a["topics"].append({"topic": "page_unavailable", "relevance_score": "1.0"})
        a["_changed"] = True

    def work(items):
        for i, a in enumerate(items):
            if not robots.allowed(a["url"]):
                add("robots_blocked")
                unavailable(a)
                continue
            try:
                full, status = page_text(a["url"])
                lead = _truncate(_clean(full)) if full else None
            except Exception:
                add("failed")
                continue
            add("fetched")
            if status in (401, 403, 429):
                if status != 429:  # 429 = troppo presto: si riprova al prossimo giro
                    unavailable(a)
                add("refused", len(items) - i)  # stop this domain for this run
                return
            if lead and len(lead) > len(a["summary"]):
                a["summary"] = lead
                a["full_text"] = full
                a["topics"] = [t for t in a["topics"] if t["topic"] != "rss_title_only"]
                a["topics"].append({"topic": "summary_from_page", "relevance_score": "1.0"})
                a["_changed"] = True
                add("enriched")
            else:
                unavailable(a)
            time.sleep(delay)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, by_domain.values()))
    return stats


def existing_urls(store, urls):
    """URLs already stored (articles_unscored, and articles on Postgres)."""
    if not urls:
        return set()
    if store.duck:
        tables = {r[0] for r in store.execute("SHOW TABLES").fetchall()}
        if "articles_unscored" not in tables:
            return set()
        return {r[0] for r in store.execute("SELECT url FROM articles_unscored").fetchall()} & set(urls)
    found = set()
    for table in ("articles_unscored", "articles"):
        if store.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()[0]:
            found |= {r[0] for r in store.execute(f"SELECT url FROM {table} WHERE url = ANY(%s)", (list(urls),)).fetchall()}
    return found


BACKFILL_HOURS = 48


def _backfill_rows(store, now, limit):
    """Stored short articles of the last BACKFILL_HOURS never tried successfully or for good."""
    if limit <= 0:
        return []
    since = now - timedelta(hours=BACKFILL_HOURS)
    if store.duck:
        tables = {r[0] for r in store.execute("SHOW TABLES").fetchall()}
        if "articles_unscored" not in tables:
            return []
        store.execute("ALTER TABLE articles_unscored ADD COLUMN IF NOT EXISTS full_text VARCHAR")
        sql = ("SELECT url, summary, topics::VARCHAR FROM articles_unscored WHERE length(summary) < %s "
               "AND fetched_at >= %s AND topics::VARCHAR NOT LIKE '%%summary_from_page%%' "
               "AND topics::VARCHAR NOT LIKE '%%page_unavailable%%' ORDER BY random() LIMIT %s")
    else:
        if not store.execute("SELECT to_regclass('articles_unscored') IS NOT NULL").fetchone()[0]:
            return []
        store.execute("ALTER TABLE articles_unscored ADD COLUMN IF NOT EXISTS full_text TEXT")
        store.commit()
        sql = ("SELECT url, summary, topics::text FROM articles_unscored WHERE length(summary) < %s "
               "AND created_at >= %s AND topics::text NOT LIKE '%%summary_from_page%%' "
               "AND topics::text NOT LIKE '%%page_unavailable%%' ORDER BY random() LIMIT %s")
    rows = store.execute(sql, (ENRICH_BELOW, since, limit)).fetchall()
    return [{"url": u, "summary": s or "", "topics": json.loads(t) if isinstance(t, str) else (t or [])}
            for u, s, t in rows]


def enrich_new(store, articles, budget, now):
    """Enrich the articles about to be inserted, then retry recent stored ones with what's left."""
    known = existing_urls(store, [a["url"] for a in articles])
    stats = enrich_articles([a for a in articles if a["url"] not in known], budget)
    left = max(budget - stats["attempted"], 0)
    old = _backfill_rows(store, now, left)
    back = enrich_articles(old, left) if old else {"enriched": 0, "attempted": 0}
    changed = [a for a in old if a.get("_changed")]
    store.executemany("UPDATE articles_unscored SET summary = %s, topics = %s, full_text = %s WHERE url = %s",
                      [(a["summary"], json.dumps(a["topics"]), a.get("full_text"), a["url"]) for a in changed])
    store.commit()
    info = (f"testo pagine: {stats['enriched']} nuovi arricchiti su {stats['candidates']} con descrizione corta "
            f"({stats['fetched']} scaricate, {stats['robots_blocked']} vietate da robots.txt, "
            f"{stats['refused']} rifiutate/rimandate, {stats['failed']} errori) | recupero: "
            f"{back['enriched']} arricchiti su {back['attempted']} ritentati")
    logger.info("[pagine] %s", info)
    return info


# ---------------------------------------------------------------- main

def collect(store, args, keys, now):
    """Fetch everything. Returns (raw articles, per_feed stats, info string)."""
    session = requests.Session()
    session.headers.update(HEADERS)
    raw, per_feed = fetch_static(session, [k for k in keys if k in DEFAULT_FEEDS])
    info = ""
    if "yahoo" in keys:
        schedule = load_schedule(store)
        if args.tickers:
            due = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
            n_due = len(due)
        else:
            companies = load_companies(store)
            due, n_due = pick_due(companies, schedule, now, args.max_ticker_requests)
            info = f"{len(companies)} ticker in companies, {len(schedule)} gia' pianificati, "
        info += f"{n_due} scaduti, interrogati {len(due)}"
        logger.info("[yahoo] %s", info)
        articles, stats, updates = fetch_yahoo(session, due, schedule, now)
        store.executemany(SCHEDULE_UPSERT, updates)
        store.commit()
        raw += articles
        per_feed["yahoo"] = stats
        ok = [u[4] for u in updates if u[5] == 0]
        if ok:
            ok.sort()
            info += (f" | prossimo controllo: mediana {ok[len(ok) // 2]:.1f}h, "
                     f"{sum(h <= 6 for h in ok)} entro 6h, {sum(h >= MAX_INTERVAL_H for h in ok)} a {MAX_INTERVAL_H:.0f}h")
    return raw, per_feed, info


def main():
    parser = argparse.ArgumentParser(description="Collect English financial news from RSS feeds")
    all_keys = list(DEFAULT_FEEDS) + ["yahoo"]
    parser.add_argument("--feeds", help="Comma-separated feed keys (default: all). Available: " + ", ".join(all_keys))
    parser.add_argument("--tickers", help="Force these Yahoo tickers (comma-separated) instead of the schedule")
    parser.add_argument("--max-ticker-requests", type=int, default=DEFAULT_TICKER_BUDGET,
                        help=f"Max Yahoo per-ticker requests per run (default {DEFAULT_TICKER_BUDGET})")
    parser.add_argument("--max-page-fetches", type=int, default=DEFAULT_PAGE_BUDGET,
                        help=f"Max article pages read with trafilatura per run (default {DEFAULT_PAGE_BUDGET}, 0 = off)")
    parser.add_argument("--dry-run", action="store_true", help="Use a local DuckDB file instead of Postgres")
    parser.add_argument("--local-db", default="output/rss_en_test.duckdb", help="DuckDB path for --dry-run")
    args = parser.parse_args()

    keys = [k.strip() for k in args.feeds.split(",")] if args.feeds else all_keys
    unknown = [k for k in keys if k not in all_keys]
    if unknown:
        raise SystemExit(f"Unknown feed keys: {unknown}. Available: {all_keys}")
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    if args.dry_run:
        import duckdb

        os.makedirs(os.path.dirname(args.local_db) or ".", exist_ok=True)
        con = duckdb.connect(args.local_db)
        try:
            store = Store(con, duck=True)
            raw, per_feed, info = collect(store, args, keys, now)
            articles = _dedup(raw)
            page_info = enrich_new(store, articles, args.max_page_fetches, now)
            result, new_by_feed = save_local(con, articles, per_feed, now)
        finally:
            con.close()
        print_report(raw, per_feed, new_by_feed)
        logger.info("Dry run: %s raw, %s unique, %s new, %s already in %s",
                    len(raw), result["total"], result["inserted"], result["skipped"], args.local_db)
        if info:
            logger.info("[yahoo] %s", info)
        logger.info("[pagine] %s", page_info)
        return

    from job_logging import finish_execution, start_execution
    from news_collector import DatabaseManager

    trigger = os.getenv("JOB_TRIGGER_SOURCE", "manual")
    exec_id = start_execution("english_news_collector", trigger, extra_metrics={"feeds": keys})
    totals = {"found": 0, "inserted": 0, "skipped": 0}
    try:
        dsn = os.getenv("DATABASE_URL")
        if dsn and dsn.startswith("postgres://"):
            dsn = dsn.replace("postgres://", "postgresql://", 1)
        db = DatabaseManager(dsn=dsn) if dsn else DatabaseManager()
        with db:
            store = Store(db.conn)
            raw, per_feed, info = collect(store, args, keys, now)
            articles = _dedup(raw)
            page_info = enrich_new(store, articles, args.max_page_fetches, now)
            totals["found"] = len(articles)
            result, new_by_feed = save_unscored(db.conn, articles)
        totals["inserted"], totals["skipped"] = result["inserted"], result["skipped"]
        feed_errors = [k for k, s in per_feed.items() if s["errors"]]
        summary = (f"English news: {totals['found']} found, {totals['inserted']} inserted, "
                   f"{totals['skipped']} duplicates skipped"
                   + (f" | feed con errori: {feed_errors}" if feed_errors else "")
                   + (f" | yahoo: {info}" if info else "")
                   + f" | {page_info}")
        logger.info(summary)
        finish_execution(exec_id, "completed", articles_found=totals["found"],
                         articles_inserted=totals["inserted"], articles_skipped=totals["skipped"],
                         summary_message=summary,
                         extra_metrics={"feeds": keys, "feed_errors": feed_errors, "new_by_feed": new_by_feed})
    except Exception as e:
        finish_execution(exec_id, "error", articles_found=totals["found"], articles_inserted=totals["inserted"],
                         error_message=str(e), summary_message=f"English news collection failed: {e}")
        raise


if __name__ == "__main__":
    main()
