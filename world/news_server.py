#!/usr/bin/env python3
"""Local news aggregation server for the WORLD/WATCH page.

The server uses only Python's standard library. It fetches a fixed allowlist of
public RSS feeds, normalizes the articles, clusters similar headlines, and
serves a small JSON API plus the static site.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import email.utils
import hashlib
import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable


ROOT = Path(__file__).resolve().parent
CACHE_FILE = ROOT / ".news-cache.json"
SOCIAL_CACHE_FILE = ROOT / ".social-cache.json"
TRANSLATION_CACHE_FILE = ROOT / ".translation-cache.json"
CACHE_SECONDS = 300
FETCH_TIMEOUT_SECONDS = 16
MAX_FEED_BYTES = 3_000_000
TRANSLATION_TIMEOUT_SECONDS = 12
MAX_TRANSLATION_TEXTS = 32


@dataclass(frozen=True)
class Feed:
    key: str
    name: str
    region: str
    url: str
    color: str


FEEDS = (
    Feed("npr", "NPR World", "Global", "https://feeds.npr.org/1004/rss.xml", "#436eaa"),
    Feed("un", "UN News", "Global", "https://news.un.org/feed/subscribe/en/news/all/rss.xml", "#2d8ab8"),
    Feed("cbs", "CBS World", "Americas", "https://www.cbsnews.com/latest/rss/world", "#c93b32"),
    Feed(
        "f24-europe",
        "France 24 Europe",
        "Europe",
        "https://www.france24.com/en/europe/rss",
        "#225f91",
    ),
    Feed(
        "f24-mideast",
        "France 24 Middle East",
        "Middle East",
        "https://www.france24.com/en/middle-east/rss",
        "#a96024",
    ),
    Feed(
        "f24-africa",
        "France 24 Africa",
        "Africa",
        "https://www.france24.com/en/africa/rss",
        "#94712b",
    ),
    Feed(
        "f24-asia",
        "France 24 Asia-Pacific",
        "Asia-Pacific",
        "https://www.france24.com/en/asia-pacific/rss",
        "#387466",
    ),
    Feed(
        "f24-americas",
        "France 24 Americas",
        "Americas",
        "https://www.france24.com/en/americas/rss",
        "#98507c",
    ),
    Feed(
        "allafrica",
        "AllAfrica",
        "Africa",
        "https://allafrica.com/tools/headlines/rdf/latest/headlines.rdf",
        "#8a5e2f",
    ),
    Feed(
        "koreaherald",
        "The Korea Herald",
        "Asia-Pacific",
        "https://www.koreaherald.com/rss/newsAll",
        "#247d9f",
    ),
)

REGION_ORDER = ("Global", "Europe", "Middle East", "Americas", "Africa", "Asia-Pacific")
REGION_LABELS = {
    "Global": "全球",
    "Europe": "欧洲",
    "Middle East": "中东",
    "Americas": "美洲",
    "Africa": "非洲",
    "Asia-Pacific": "亚太",
}

REGION_TERMS = {
    "Middle East": (
        "israel",
        "gaza",
        "hamas",
        "palestinian",
        "iran",
        "tehran",
        "iraq",
        "syria",
        "lebanon",
        "saudi",
        "yemen",
        "uae",
        "qatar",
        "turkey",
        "türkiye",
        "egypt",
    ),
    "Asia-Pacific": (
        "china",
        "chinese",
        "beijing",
        "taiwan",
        "japan",
        "tokyo",
        "korea",
        "seoul",
        "india",
        "indian",
        "australia",
        "pacific",
        "philippines",
        "indonesia",
        "vietnam",
        "thailand",
        "pakistan",
        "bangladesh",
        "singapore",
        "malaysia",
        "hong kong",
    ),
    "Africa": (
        "africa",
        "african",
        "kenya",
        "nigeria",
        "ethiopia",
        "sudan",
        "congo",
        "south africa",
        "mozambique",
        "somalia",
        "ghana",
        "uganda",
        "tanzania",
        "morocco",
        "libya",
    ),
    "Europe": (
        "ukraine",
        "russia",
        "moscow",
        "britain",
        "british",
        "france",
        "french",
        "germany",
        "german",
        "europe",
        "european",
        "italy",
        "spain",
        "poland",
        "serbia",
        "romania",
        "netherlands",
        "sweden",
        "norway",
        "finland",
        "nato",
    ),
    "Americas": (
        "united states",
        "u.s.",
        "washington",
        "trump",
        "american",
        "canada",
        "mexico",
        "brazil",
        "argentina",
        "chile",
        "colombia",
        "venezuela",
        "cuba",
        "haiti",
        "peru",
        "ecuador",
        "bolivia",
    ),
}

STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "has",
    "have",
    "in",
    "into",
    "is",
    "it",
    "its",
    "of",
    "on",
    "or",
    "says",
    "that",
    "the",
    "their",
    "this",
    "to",
    "was",
    "with",
    "will",
    "world",
}


@dataclass
class Article:
    id: str
    title: str
    summary: str
    link: str
    published: str
    source_key: str
    source_name: str
    source_color: str
    region: str
    region_label: str


_cache_lock = threading.Lock()
_memory_cache: dict | None = None
_memory_cache_time = 0.0
_translation_lock = threading.Lock()
_translation_cache: dict[str, str] | None = None
_social_lock = threading.Lock()
_social_cache: dict | None = None
_social_cache_time = 0.0


def clean_text(value: str | None, limit: int | None = None) -> str:
    if not value:
        return ""
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", value, flags=re.I | re.S)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.I | re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip(" ,.;:") + "…"
    return text


def parse_date(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    value = clean_text(value)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        normalized = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


def detect_region(title: str, summary: str, feed_region: str) -> str:
    if feed_region != "Global":
        return feed_region
    haystack = f" {title.lower()} {summary.lower()} "
    for region in ("Middle East", "Asia-Pacific", "Africa", "Europe", "Americas"):
        if any(term in haystack for term in REGION_TERMS[region]):
            return region
    return "Global"


def fetch_feed(feed: Feed) -> tuple[Feed, list[Article], float, str | None]:
    started = time.monotonic()
    request = urllib.request.Request(
        feed.url,
        headers={
            "User-Agent": "WORLD-WATCH/1.0 (+local RSS reader)",
            "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.5",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            payload = response.read(MAX_FEED_BYTES + 1)
        if len(payload) > MAX_FEED_BYTES:
            raise ValueError("feed exceeds size limit")
        root = ET.fromstring(payload)
    except Exception as exc:  # noqa: BLE001 - source failures are part of the API contract.
        return feed, [], round((time.monotonic() - started) * 1000), str(exc)[:180]

    atom = "{http://www.w3.org/2005/Atom}"
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(f".//{atom}entry")

    articles: list[Article] = []
    for index, node in enumerate(nodes[:80]):
        title = clean_text(
            node.findtext("title") or node.findtext(f"{atom}title"),
            limit=220,
        )
        if not title:
            continue
        summary = clean_text(
            node.findtext("description")
            or node.findtext("summary")
            or node.findtext(f"{atom}summary")
            or node.findtext(f"{atom}content"),
            limit=360,
        )
        link = clean_text(node.findtext("link"))
        if not link:
            link_node = node.find(f"{atom}link")
            link = link_node.get("href", "") if link_node is not None else ""
        if not link.startswith(("http://", "https://")):
            continue
        published_raw = (
            node.findtext("pubDate")
            or node.findtext("{http://purl.org/dc/elements/1.1/}date")
            or node.findtext(f"{atom}updated")
            or node.findtext(f"{atom}published")
        )
        published = parse_date(published_raw)
        region = detect_region(title, summary, feed.region)
        item_id = hashlib.sha1(
            f"{feed.key}|{link}|{index}".encode("utf-8")
        ).hexdigest()[:14]
        articles.append(
            Article(
                id=item_id,
                title=title,
                summary=summary,
                link=link,
                published=published.isoformat(),
                source_key=feed.key,
                source_name=feed.name,
                source_color=feed.color,
                region=region,
                region_label=REGION_LABELS[region],
            )
        )

    return feed, articles, round((time.monotonic() - started) * 1000), None


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[\w'-]{3,}", title.lower(), flags=re.UNICODE)
    return {word for word in words if word not in STOPWORDS}


def same_story(first: Article, second: Article) -> bool:
    first_tokens = title_tokens(first.title)
    second_tokens = title_tokens(second.title)
    if not first_tokens or not second_tokens:
        return False
    overlap = first_tokens & second_tokens
    if len(overlap) < 3:
        return False
    containment = len(overlap) / min(len(first_tokens), len(second_tokens))
    return containment >= 0.62


def cluster_articles(articles: Iterable[Article]) -> list[dict]:
    sorted_articles = sorted(articles, key=lambda item: item.published, reverse=True)
    groups: list[list[Article]] = []
    for article in sorted_articles:
        for group in groups:
            if any(same_story(article, member) for member in group[:4]):
                group.append(article)
                break
        else:
            groups.append([article])

    clusters: list[dict] = []
    now = datetime.now(timezone.utc)
    for group in groups:
        group.sort(key=lambda item: item.published, reverse=True)
        lead = group[0]
        sources = {item.source_key: item.source_name for item in group}
        regions = [item.region for item in group if item.region != "Global"]
        region = max(set(regions), key=regions.count) if regions else lead.region
        try:
            lead_time = datetime.fromisoformat(lead.published)
            age_hours = max(0.0, (now - lead_time).total_seconds() / 3600)
        except ValueError:
            age_hours = 0.0
        score = round(len(sources) * 18 + max(0.0, 72.0 - age_hours) * 0.35, 2)
        cluster_id = hashlib.sha1(
            ("cluster|" + "|".join(sorted(item.id for item in group))).encode("utf-8")
        ).hexdigest()[:14]
        clusters.append(
            {
                "id": cluster_id,
                "title": lead.title,
                "summary": lead.summary,
                "published": lead.published,
                "region": region,
                "region_label": REGION_LABELS[region],
                "source_count": len(sources),
                "sources": list(sources.values()),
                "score": score,
                "articles": [asdict(item) for item in group],
            }
        )

    clusters.sort(
        key=lambda item: (item["source_count"], item["score"], item["published"]),
        reverse=True,
    )
    return clusters


def load_cache() -> dict | None:
    try:
        payload = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "clusters" in payload:
            return payload
    except (OSError, json.JSONDecodeError):
        pass
    return None


def translation_cache() -> dict[str, str]:
    global _translation_cache
    if _translation_cache is None:
        try:
            payload = json.loads(TRANSLATION_CACHE_FILE.read_text(encoding="utf-8"))
            _translation_cache = payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            _translation_cache = {}
    return _translation_cache


def save_translation_cache() -> None:
    try:
        TRANSLATION_CACHE_FILE.write_text(
            json.dumps(translation_cache(), ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def is_mostly_chinese(text: str) -> bool:
    if not text:
        return False
    chinese = sum("\u4e00" <= char <= "\u9fff" for char in text)
    return chinese >= max(2, len(text) * 0.18)


def translate_text(text: str) -> str | None:
    text = clean_text(text, limit=480)
    if not text or is_mostly_chinese(text):
        return text
    cache_key = hashlib.sha1(text.encode("utf-8")).hexdigest()
    with _translation_lock:
        cached = translation_cache().get(cache_key)
    if cached:
        return cached

    query = urllib.parse.urlencode(
        {
            "q": text,
            "langpair": "en|zh-CN",
        }
    )
    request = urllib.request.Request(
        f"https://api.mymemory.translated.net/get?{query}",
        headers={
            "User-Agent": "WORLD-WATCH/1.0 (+local RSS reader)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(
            request, timeout=TRANSLATION_TIMEOUT_SECONDS
        ) as response:
            payload = json.loads(response.read(500_000))
        translated = clean_text(payload.get("responseData", {}).get("translatedText"))
        if (
            payload.get("responseStatus") != 200
            or not translated
            or "MYMEMORY WARNING" in translated.upper()
        ):
            return None
        with _translation_lock:
            translation_cache()[cache_key] = translated
        return translated
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def translate_batch(texts: list[object]) -> dict:
    unique_texts = []
    seen = set()
    for value in texts[:MAX_TRANSLATION_TEXTS]:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        unique_texts.append(text)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        translated_values = list(pool.map(translate_text, unique_texts))

    translations = {
        source: translated
        for source, translated in zip(unique_texts, translated_values)
        if translated
    }
    save_translation_cache()
    return {
        "translations": translations,
        "translated": len(translations),
        "failed": len(unique_texts) - len(translations),
        "provider": "MyMemory",
    }


def fetch_json(url: str) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "WORLD-WATCH/1.0 (+local RSS reader)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return json.loads(response.read(MAX_FEED_BYTES))


def load_social_cache() -> dict | None:
    try:
        payload = json.loads(SOCIAL_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "items" in payload:
            return payload
    except (OSError, json.JSONDecodeError):
        pass
    return None


def fetch_hackernews_social() -> list[dict]:
    payload = fetch_json(
        "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=20"
    )
    items = []
    for rank, hit in enumerate(payload.get("hits", []), 1):
        title = clean_text(hit.get("title"), limit=240)
        object_id = str(hit.get("objectID") or "")
        if not title or not object_id:
            continue
        items.append(
            {
                "id": f"hn-{object_id}",
                "title": title,
                "summary": clean_text(
                    hit.get("story_text") or hit.get("comment_text"),
                    limit=260,
                ),
                "platform": "Hacker News",
                "platform_key": "hackernews",
                "score": int(hit.get("points") or 0),
                "comments": int(hit.get("num_comments") or 0),
                "author": clean_text(hit.get("author")),
                "community": "Front Page",
                "published": hit.get("created_at") or "",
                "discussion_url": f"https://news.ycombinator.com/item?id={object_id}",
                "url": hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}",
                "rank": rank,
            }
        )
    return items


def fetch_lemmy_social() -> list[dict]:
    payload = fetch_json(
        "https://lemmy.world/api/v3/post/list?type_=All&sort=TopDay&limit=30"
    )
    items = []
    excluded_communities = {
        "memes",
        "politicalmemes",
        "comicstrips",
        "lemmyshitpost",
        "microblogmemes",
        "effectivelyall",
    }
    for rank, entry in enumerate(payload.get("posts", []), 1):
        post = entry.get("post", {})
        counts = entry.get("counts", {})
        community = entry.get("community", {})
        creator = entry.get("creator", {})
        title = clean_text(post.get("name"), limit=240)
        post_id = post.get("id")
        if (
            not title
            or post_id is None
            or post.get("nsfw")
            or community.get("name") in excluded_communities
        ):
            continue
        items.append(
            {
                "id": f"lemmy-{post_id}",
                "title": title,
                "summary": clean_text(post.get("body"), limit=260),
                "platform": "Lemmy",
                "platform_key": "lemmy",
                "score": int(counts.get("score") or 0),
                "comments": int(counts.get("comments") or 0),
                "author": clean_text(creator.get("name")),
                "community": f"!{community.get('name', '')}@{community.get('actor_id', '').split('/')[2] if community.get('actor_id') else 'lemmy.world'}",
                "published": post.get("published") or "",
                "discussion_url": f"https://lemmy.world/post/{post_id}",
                "url": post.get("url") or f"https://lemmy.world/post/{post_id}",
                "rank": rank,
            }
        )
    return items


def build_social_snapshot(force: bool = False) -> dict:
    global _social_cache, _social_cache_time
    with _social_lock:
        now = time.time()
        if (
            not force
            and _social_cache
            and now - _social_cache_time < CACHE_SECONDS
        ):
            return _social_cache

        cached = load_social_cache()
        fetchers = (
            ("Hacker News", fetch_hackernews_social),
            ("Lemmy", fetch_lemmy_social),
        )
        items: list[dict] = []
        health: list[dict] = []

        def run_fetcher(name: str, fetcher):
            started = time.monotonic()
            try:
                results = fetcher()
                return name, results, round((time.monotonic() - started) * 1000), None
            except Exception as exc:  # noqa: BLE001
                return (
                    name,
                    [],
                    round((time.monotonic() - started) * 1000),
                    str(exc)[:180],
                )

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda pair: run_fetcher(*pair), fetchers))

        for name, platform_items, latency_ms, error in results:
            items.extend(platform_items)
            health.append(
                {
                    "name": name,
                    "status": "online" if error is None else "offline",
                    "count": len(platform_items),
                    "latency_ms": latency_ms,
                    "error": error,
                }
            )

        interleaved = []
        hn_items = [item for item in items if item["platform_key"] == "hackernews"]
        lemmy_items = [item for item in items if item["platform_key"] == "lemmy"]
        for index in range(max(len(hn_items), len(lemmy_items))):
            if index < len(hn_items):
                interleaved.append(hn_items[index])
            if index < len(lemmy_items):
                interleaved.append(lemmy_items[index])

        snapshot = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "mode": "live" if any(item["status"] == "online" for item in health) else "offline",
            "items": interleaved,
            "sources": health,
        }
        if snapshot["mode"] == "live":
            _social_cache = snapshot
            _social_cache_time = now
            try:
                SOCIAL_CACHE_FILE.write_text(
                    json.dumps(snapshot, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                pass
            return snapshot
        if cached:
            cached = dict(cached)
            cached["mode"] = "cache"
            return cached
        return snapshot


def build_snapshot(force: bool = False) -> dict:
    global _memory_cache, _memory_cache_time
    with _cache_lock:
        now = time.time()
        if not force and _memory_cache and now - _memory_cache_time < CACHE_SECONDS:
            return _memory_cache
        cached = load_cache()
        if not force and cached and now - _memory_cache_time < CACHE_SECONDS:
            return cached

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(FEEDS)) as pool:
            results = list(pool.map(fetch_feed, FEEDS))

        articles: list[Article] = []
        health: list[dict] = []
        for feed, feed_articles, latency_ms, error in results:
            articles.extend(feed_articles)
            health.append(
                {
                    "key": feed.key,
                    "name": feed.name,
                    "region": feed.region,
                    "region_label": REGION_LABELS[feed.region],
                    "status": "online" if error is None else "offline",
                    "count": len(feed_articles),
                    "latency_ms": latency_ms,
                    "error": error,
                }
            )

        unique_articles: dict[str, Article] = {}
        for article in articles:
            unique_articles.setdefault(article.link, article)
        clean_articles = list(unique_articles.values())
        clusters = cluster_articles(clean_articles)

        region_counts = {region: 0 for region in REGION_ORDER}
        for cluster in clusters:
            region_counts[cluster["region"]] += 1

        online = sum(1 for item in health if item["status"] == "online")
        snapshot = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "mode": "live" if online else "offline",
            "feeds_total": len(FEEDS),
            "feeds_online": online,
            "articles_total": len(clean_articles),
            "clusters_total": len(clusters),
            "region_counts": region_counts,
            "clusters": clusters,
            "sources": health,
        }

        if online:
            _memory_cache = snapshot
            _memory_cache_time = now
            try:
                CACHE_FILE.write_text(
                    json.dumps(snapshot, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                pass
            return snapshot

        if cached:
            cached = dict(cached)
            cached["mode"] = "cache"
            cached["source_errors"] = health
            return cached
        return snapshot


def parse_hours(value: str | None) -> int:
    try:
        hours = int(value or "24")
    except ValueError:
        hours = 24
    return hours if hours in {6, 24, 72, 168, 720} else 24


def filter_snapshot(snapshot: dict, region: str, hours: int, query: str) -> dict:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    needle = query.strip().lower()
    filtered: list[dict] = []
    region_counts = {item: 0 for item in REGION_ORDER}

    for cluster in snapshot["clusters"]:
        matching_articles = []
        time_query_articles = []
        for article in cluster["articles"]:
            try:
                published = datetime.fromisoformat(article["published"])
            except ValueError:
                continue
            if published < cutoff:
                continue
            haystack = f"{article['title']} {article['summary']}".lower()
            if needle and needle not in haystack:
                continue
            time_query_articles.append(article)
            if region != "all" and article["region"] != region:
                continue
            matching_articles.append(article)
        if time_query_articles:
            lead_region = max(
                (article["region"] for article in time_query_articles),
                key=lambda value: sum(
                    article["region"] == value for article in time_query_articles
                ),
            )
            region_counts[lead_region] += 1
        if not matching_articles:
            continue
        item = dict(cluster)
        item["articles"] = matching_articles
        item["sources"] = list(dict.fromkeys(a["source_name"] for a in matching_articles))
        item["source_count"] = len(item["sources"])
        filtered.append(item)

    filtered.sort(
        key=lambda item: (item["source_count"], item["score"], item["published"]),
        reverse=True,
    )
    result = dict(snapshot)
    result["clusters"] = filtered
    result["clusters_total"] = len(filtered)
    result["region_counts"] = region_counts
    return result


class NewsHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/health":
            body = json.dumps(
                {
                    "status": "ok",
                    "service": "world-watch",
                    "translation": "MyMemory",
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/social":
            params = urllib.parse.parse_qs(parsed.query)
            force = params.get("refresh", ["0"])[0] == "1"
            try:
                payload = build_social_snapshot(force=force)
                status = 200
            except Exception as exc:  # noqa: BLE001
                payload = {
                    "mode": "error",
                    "error": str(exc)[:300],
                    "items": [],
                    "sources": [],
                }
                status = 500
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path != "/api/news":
            super().do_GET()
            return

        params = urllib.parse.parse_qs(parsed.query)
        region = params.get("region", ["all"])[0]
        if region not in {"all", *REGION_ORDER}:
            region = "all"
        hours = parse_hours(params.get("hours", ["24"])[0])
        query = params.get("q", [""])[0][:120]
        force = params.get("refresh", ["0"])[0] == "1"

        try:
            snapshot = build_snapshot(force=force)
            payload = filter_snapshot(snapshot, region, hours, query)
            status = 200
        except Exception as exc:  # noqa: BLE001
            payload = {
                "mode": "error",
                "error": str(exc)[:300],
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "clusters": [],
                "sources": [],
            }
            status = 500

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/translate":
            self.send_error(404)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0 or content_length > 64_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(content_length))
            texts = payload.get("texts", [])
            if not isinstance(texts, list):
                raise ValueError("texts must be a list")
            result = translate_batch(texts)
            status = 200
        except (ValueError, json.JSONDecodeError) as exc:
            result = {"error": str(exc), "translations": {}}
            status = 400
        except Exception as exc:  # noqa: BLE001
            result = {"error": str(exc)[:300], "translations": {}}
            status = 500

        body = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[news] {self.address_string()} - {fmt % args}")


def main() -> None:
    parser = argparse.ArgumentParser(description="WORLD/WATCH local news server")
    parser.add_argument("--port", type=int, default=4181)
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.bind, args.port), NewsHandler)
    print(f"WORLD/WATCH running at http://{args.bind}:{args.port}/news.html")
    print("Press Control-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
