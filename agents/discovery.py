"""Agent 1: Discovery — RSS, web scraping, Google News monitoring."""
import asyncio
import hashlib
import logging
import re
from datetime import datetime
from urllib.parse import urlparse, urlunparse

import feedparser
import httpx
from bs4 import BeautifulSoup

import sys
sys.path.insert(0, "/opt/content-pipeline")
from database import fetch_all, execute, insert_returning_id

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("discovery")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CESContentBot/1.0; +https://quietimpact.ai)"
}


def normalize_url(url: str) -> str:
    """Normalize URL for dedup: strip fragments, trailing slashes, lowercase host."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    normalized = urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        parsed.path.rstrip("/"),
        parsed.params,
        parsed.query,
        ""  # drop fragment
    ))
    return normalized


def make_fingerprint(url: str, title: str) -> str:
    """SHA256(normalized_url + lowercase_title)."""
    content = normalize_url(url) + (title or "").lower().strip()
    return hashlib.sha256(content.encode()).hexdigest()


async def get_active_sources():
    return await fetch_all(
        "SELECT * FROM content.sources WHERE active = true ORDER BY id"
    )


async def fingerprint_exists(fp: str) -> bool:
    row = await fetch_all(
        "SELECT 1 FROM content.fingerprints WHERE fingerprint = :fp",
        {"fp": fp}
    )
    return len(row) > 0


async def insert_fingerprint(fp: str, source_id: int):
    await execute(
        "INSERT INTO content.fingerprints (fingerprint, source_id) VALUES (:fp, :sid) ON CONFLICT DO NOTHING",
        {"fp": fp, "sid": source_id}
    )


async def insert_raw_item(source_id: int, fp: str, url: str, title: str,
                           raw_text: str, published_at=None):
    await execute(
        """INSERT INTO content.raw_items
           (source_id, fingerprint, external_url, title, raw_text, published_at)
           VALUES (:sid, :fp, :url, :title, :text, :pub)""",
        {"sid": source_id, "fp": fp, "url": url, "title": title,
         "text": raw_text, "pub": published_at}
    )


async def update_last_checked(source_id: int):
    await execute(
        "UPDATE content.sources SET last_checked_at = now() WHERE id = :sid",
        {"sid": source_id}
    )


async def fetch_rss(url: str) -> list[dict]:
    """Fetch and parse an RSS feed."""
    items = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()

    feed = feedparser.parse(resp.text)
    for entry in feed.entries:
        pub_date = None
        if hasattr(entry, "published_parsed") and entry.published_parsed:
            pub_date = datetime(*entry.published_parsed[:6])

        items.append({
            "url": getattr(entry, "link", ""),
            "title": getattr(entry, "title", ""),
            "text": getattr(entry, "summary", getattr(entry, "description", "")),
            "published_at": pub_date,
        })
    return items


async def scrape_page(url: str, config: dict) -> list[dict]:
    """Scrape a web page using CSS selectors from config."""
    items = []
    selectors = config or {}
    item_selector = selectors.get("item_selector", "article")
    title_selector = selectors.get("title_selector", "h2 a, h3 a, .title a")
    text_selector = selectors.get("text_selector", "p")

    async with httpx.AsyncClient(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    for article in soup.select(item_selector)[:20]:  # cap at 20 per source
        title_el = article.select_one(title_selector)
        if not title_el:
            continue

        title = title_el.get_text(strip=True)
        link = title_el.get("href", "")
        if link and not link.startswith("http"):
            # relative URL
            parsed = urlparse(url)
            link = f"{parsed.scheme}://{parsed.netloc}{link}"

        text_parts = [p.get_text(strip=True) for p in article.select(text_selector)]
        text = " ".join(text_parts)

        items.append({
            "url": link,
            "title": title,
            "text": text[:2000],  # cap text length
            "published_at": None,
        })
    return items


async def search_google_news(keywords: list[str]) -> list[dict]:
    """Search Google News RSS for each keyword set."""
    items = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        for kw in keywords:
            query = kw.replace(" ", "+")
            url = f"https://news.google.com/rss/search?q={query}+when:7d&hl=en-US&gl=US&ceid=US:en"
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                feed = feedparser.parse(resp.text)
                for entry in feed.entries[:10]:  # cap per keyword
                    pub_date = None
                    if hasattr(entry, "published_parsed") and entry.published_parsed:
                        pub_date = datetime(*entry.published_parsed[:6])
                    items.append({
                        "url": getattr(entry, "link", ""),
                        "title": getattr(entry, "title", ""),
                        "text": getattr(entry, "summary", ""),
                        "published_at": pub_date,
                    })
            except Exception as e:
                log.warning(f"Google News search failed for '{kw}': {e}")
                continue
    return items


async def run_discovery():
    sources = await get_active_sources()
    log.info(f"Checking {len(sources)} active sources")

    total_new = 0
    for source in sources:
        try:
            if source["source_type"] == "rss":
                items = await fetch_rss(source["url"])
            elif source["source_type"] == "web_scrape":
                items = await scrape_page(source["url"], source.get("config", {}))
            elif source["source_type"] == "google_news":
                items = await search_google_news(source.get("keywords", []))
            else:
                log.warning(f"Unknown source type: {source['source_type']}")
                continue

            new_count = 0
            for item in items:
                fp = make_fingerprint(item["url"], item["title"])
                if not await fingerprint_exists(fp):
                    await insert_fingerprint(fp, source["id"])
                    await insert_raw_item(
                        source["id"], fp,
                        item["url"], item["title"],
                        item.get("text", ""),
                        item.get("published_at")
                    )
                    new_count += 1

            await update_last_checked(source["id"])
            log.info(f"{source['name']}: {len(items)} found, {new_count} new")
            total_new += new_count

        except Exception as e:
            log.error(f"{source['name']} failed: {e}")
            continue

    log.info(f"Discovery complete: {total_new} new items total")


if __name__ == "__main__":
    asyncio.run(run_discovery())
