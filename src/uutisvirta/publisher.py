"""Read publication metadata and introductory paragraphs from publisher pages."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit

import httpx


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.links = []
        self.feed_url = ""
        self.paragraphs = []
        self.times = []
        self._paragraph = None
        self._json = None
        self._hidden = False
        self.visible = []
        self.structured = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style"):
            self._hidden = True
        if tag == "meta":
            self.meta[attrs.get("property") or attrs.get("name")] = attrs.get("content", "")
        elif tag == "link" and attrs.get("type") in ("application/rss+xml", "application/atom+xml"):
            self.feed_url = attrs.get("href", "")
        elif tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        elif tag == "time" and attrs.get("datetime"):
            self.times.append(attrs["datetime"])
        elif tag == "p":
            self._paragraph = []
        elif tag == "script" and attrs.get("type") == "application/ld+json":
            self._json = []

    def handle_data(self, data):
        if self._json is not None:
            self._json.append(data)
        elif not self._hidden:
            self.visible.append(data.strip())
            if self._paragraph is not None:
                self._paragraph.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._hidden = False
        if tag == "script" and self._json is not None:
            try:
                self.structured.extend(_articles(json.loads("".join(self._json))))
            except ValueError:
                pass
            self._json = None
        if tag == "p" and self._paragraph is not None:
            self.paragraphs.append(" ".join("".join(self._paragraph).split()))
            self._paragraph = None

    def introduction(self):
        description = self.meta.get("og:description") or self.meta.get("description", "")
        paragraphs = [p for p in self.paragraphs if len(p) >= 70 and p != description]
        return " ".join([description, *paragraphs]).strip()[:500]

    def publication_date(self):
        dates = [self.meta.get("article:published_time")]
        dates.extend(entry.get("datePublished") for entry in self.structured)
        for value in [*dates, *self.times[:1]]:
            if not isinstance(value, str):
                continue
            try:
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        # Some publisher pages print the publication date in the byline.
        match = re.search(r"\bPublished(?: on)?\s*[:·]?\s*([A-Za-z]+ \d{1,2}, \d{4})\b",
                          " ".join(self.visible), re.IGNORECASE)
        if match:
            for fmt in ("%B %d, %Y", "%b %d, %Y"):
                try:
                    return datetime.strptime(match[1], fmt).replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
        return None


def _articles(data):
    if isinstance(data, list):
        for entry in data:
            yield from _articles(entry)
    elif isinstance(data, dict):
        if "datePublished" in data:
            yield data
        yield from _articles(data.get("@graph", []))


def read_page(url):
    response = httpx.get(url, follow_redirects=True, timeout=8)
    response.raise_for_status()
    page = Page()
    page.feed(response.text)
    return page


def article_urls(page, index):
    root = urlsplit(index)
    seen = set()
    for link in page.links:
        url = urlsplit(urljoin(index, link))
        path = url.path.rstrip("/")
        if (url.scheme, url.netloc) != (root.scheme, root.netloc):
            continue
        # Engineering's index also links articles published under /research/.
        if path.rpartition("/")[0] not in (root.path.rstrip("/"), "/research") or path in seen:
            continue
        seen.add(path)
        yield url._replace(path=path, query="", fragment="").geturl()
