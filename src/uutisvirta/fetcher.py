from __future__ import annotations

from calendar import timegm
from itertools import islice
import logging
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Any

import feedparser
import httpx

from . import publisher

log = logging.getLogger(__name__)


@dataclass
class NewsItem:
    title: str
    url: str
    summary: str
    published_dt: datetime
    source_name: str
    source_type: str  # "rss" | "google_news"


def fetch(stream_config: dict) -> list[NewsItem]:
    cfg = stream_config.get("digest_config", {})
    lookback_hours = cfg.get("lookback_hours", 26)
    max_per_source = cfg.get("max_rss_items_per_source", 20)
    max_final = cfg.get("max_final_items", 30)

    cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=lookback_hours)

    items: list[NewsItem] = []

    for source in stream_config.get("rss_sources", []):
        try:
            fetched = _fetch_rss(source, cutoff, max_per_source)
            items.extend(fetched)
            log.info("RSS %s: %d items", source["name"], len(fetched))
        except Exception as exc:
            log.warning("RSS fetch failed for %s: %s", source.get("name"), exc)

    for keyword in stream_config.get("keyword_searches", []):
        try:
            source = {"name": f"Google News: {keyword}", "url": _google_news_url(keyword), "source_type": "google_news"}
            fetched = _fetch_rss(source, cutoff, max_per_source)
            log.info("Google News '%s': %d items", keyword, len(fetched))
            items.extend(fetched)
        except Exception as exc:
            log.warning("Google News fetch failed for '%s': %s", keyword, exc)

    priority = [s["name"] for s in stream_config.get("rss_sources", []) if s.get("priority")]
    items.sort(key=lambda i: i.source_name not in priority)
    for item in items:
        if item.source_name in priority and _is_likely_paywalled(item):
            try:
                item.summary = publisher.read_page(item.url).introduction() or item.summary
            except httpx.HTTPError as exc:
                log.warning("Johdannon haku epäonnistui: %s", exc)
    before_paywall = len(items)
    items = [i for i in items if not _is_likely_paywalled(i)]
    dropped = before_paywall - len(items)
    if dropped:
        log.info("Filtered %d likely-paywalled items", dropped)
    items = _deduplicate(items)
    items.sort(key=lambda x: x.published_dt, reverse=True)
    reserved = []
    for name in priority:
        reserved.extend(islice((i for i in items if i.source_name == name), 2))
    reserved_urls = {item.url for item in reserved}
    selected = (reserved + [i for i in items if i.url not in reserved_urls])[:max_final]
    return sorted(selected, key=lambda i: i.published_dt, reverse=True)


def _fetch_rss(source: dict, cutoff: datetime, max_items: int) -> list[NewsItem]:
    url = source["url"]
    if source.get("kind") == "engineering_index":
        index = publisher.read_page(url)
        if index.feed_url:
            feed_url = urllib.parse.urljoin(url, index.feed_url)
            if urllib.parse.urlsplit(feed_url).netloc == urllib.parse.urlsplit(url).netloc:
                return _fetch_rss({**source, "kind": "rss", "url": feed_url}, cutoff, max_items)
        items = []
        for article_url in islice(publisher.article_urls(index, url), max_items):
            try:
                page = publisher.read_page(article_url)
            except httpx.HTTPError as exc:
                log.warning("Artikkelin haku epäonnistui: %s", exc)
                continue
            published = page.publication_date()
            title = page.meta.get("og:title") or next(
                (entry["headline"] for entry in page.structured if entry.get("headline")), ""
            )
            if title and published and cutoff <= published <= datetime.now(timezone.utc):
                items.append(NewsItem(title, article_url, page.introduction(), published, source["name"], "web"))
        return items
    parsed = feedparser.parse(url)
    source_type = source.get("source_type", "rss")
    items = []
    for entry in parsed.entries[:max_items]:
        published = _parse_feed_date(entry)
        if published and published < cutoff:
            continue
        summary = (
            getattr(entry, "summary", "")
            or getattr(entry, "description", "")
            or ""
        )
        summary = _strip_html(summary)[:500]
        items.append(NewsItem(
            title=entry.get("title", "").strip(),
            url=entry.get("link", ""),
            summary=summary,
            published_dt=published or datetime.now(tz=timezone.utc),
            source_name=source["name"],
            source_type=source_type,
        ))
    return items


def _deduplicate(items: list[NewsItem]) -> list[NewsItem]:
    seen_urls: set[str] = set()
    unique: list[NewsItem] = []
    for item in items:
        if item.url in seen_urls:
            continue
        seen_urls.add(item.url)
        # title similarity check against already-kept items
        if _is_duplicate_title(item.title, unique):
            continue
        unique.append(item)
    return unique


def _is_duplicate_title(title: str, existing: list[NewsItem]) -> bool:
    tokens_a = set(title.lower().split())
    if len(tokens_a) < 4:
        return False
    for item in existing:
        tokens_b = set(item.title.lower().split())
        if not tokens_b:
            continue
        overlap = len(tokens_a & tokens_b) / max(len(tokens_a), len(tokens_b))
        if overlap >= 0.8:
            return True
    return False


def _parse_feed_date(entry: Any) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        val = getattr(entry, attr, None)
        if val:
            try:
                ts = timegm(val)
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except Exception:
                pass
    return None


def _parse_iso(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _strip_html(text: str) -> str:
    import re
    return re.sub(r"<[^>]+>", "", text).strip()


_MIN_SUMMARY_CHARS = 150


def _is_likely_paywalled(item: NewsItem) -> bool:
    # Short summary is the primary signal: paywalled RSS entries contain only a teaser.
    # Domain-based blocking is intentionally avoided — many sites mix free and paid content.
    if len(item.summary.strip()) < _MIN_SUMMARY_CHARS:
        return True
    return False


def _google_news_url(keyword: str) -> str:
    q = urllib.parse.quote_plus(keyword)
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def fetch_article_text(url: str, timeout: int = 8) -> str | None:
    """Fetch and extract plain text from an article URL. Returns up to 3000 chars or None on failure."""
    import urllib.request
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; Uutisvirta/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if "html" not in resp.headers.get("Content-Type", "").lower():
                return None
            raw = resp.read(60_000).decode("utf-8", errors="replace")
        text = _strip_html(raw).strip()
        return text[:3000] if len(text) >= 200 else None
    except Exception:
        return None
