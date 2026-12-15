#!/usr/bin/env python3
"""Build the static data snapshot used by the public intelligence page."""

from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any


NEWSNOW_API = "https://newsnow.busiyi.world/api/s"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

SOURCES = [
    ("toutiao", "今日头条", "general", "综合热榜"),
    ("wallstreetcn-hot", "华尔街见闻", "finance", "财经市场"),
    ("thepaper", "澎湃新闻", "general", "综合资讯"),
    ("bilibili-hot-search", "哔哩哔哩", "general", "综合热榜"),
    ("cls-hot", "财联社", "finance", "财经市场"),
    ("ifeng", "凤凰网", "general", "综合资讯"),
    ("tieba", "百度贴吧", "general", "综合热榜"),
    ("weibo", "微博", "general", "综合热榜"),
    ("douyin", "抖音", "general", "综合热榜"),
    ("zhihu", "知乎", "general", "综合热榜"),
    ("jin10", "金十数据", "finance", "财经市场"),
    ("36kr-quick", "36氪快讯", "tech", "科技产业"),
    ("tencent", "腾讯新闻", "general", "综合资讯"),
    ("gelonghui", "格隆汇", "finance", "财经市场"),
    ("xueqiu", "雪球", "finance", "财经市场"),
]

FEEDS = [
    ("chinanews", "中国新闻网", "https://www.chinanews.com.cn/rss/scroll-news.xml"),
    ("ithome", "IT之家", "https://www.ithome.com/rss/"),
    ("sspai", "少数派", "https://sspai.com/feed"),
]

HTML_TAGS = re.compile(r"<[^>]+>")
WHITESPACE = re.compile(r"\s+")


def fetch_bytes(url: str, timeout: int = 25, retries: int = 3) -> bytes:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, application/xml, text/xml, */*",
                    "Cache-Control": "no-cache",
                },
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"request failed for {url}: {last_error}")


def clean_text(value: Any, limit: int = 360) -> str:
    text = html.unescape(str(value or ""))
    text = HTML_TAGS.sub(" ", text)
    text = WHITESPACE.sub(" ", text).strip()
    return text[:limit]


def epoch_to_iso(value: Any) -> str:
    try:
        timestamp = float(value)
        if timestamp <= 0:
            return ""
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def normalize_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        return ""


def fetch_newsnow_source(definition: tuple[str, str, str, str]) -> dict[str, Any]:
    source_id, name, category, group = definition
    url = f"{NEWSNOW_API}?id={source_id}&latest"
    try:
        payload = json.loads(fetch_bytes(url).decode("utf-8", errors="replace"))
        status = str(payload.get("status") or "error")
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in payload.get("items") or []:
            title = clean_text(raw.get("title"), 180)
            item_url = str(raw.get("url") or raw.get("mobileUrl") or "").strip()
            if not title or not item_url.startswith(("http://", "https://")):
                continue
            key = title.casefold()
            if key in seen:
                continue
            seen.add(key)
            items.append(
                {
                    "id": str(raw.get("id") or len(items)),
                    "title": title,
                    "url": item_url,
                    "published_at": epoch_to_iso(raw.get("pubDate")),
                }
            )
        return {
            "id": source_id,
            "name": name,
            "category": category,
            "group": group,
            "ok": status in {"success", "cache"} and bool(items),
            "status": status,
            "updated_at": epoch_to_iso(payload.get("updatedTime")),
            "items": items,
        }
    except Exception as exc:  # noqa: BLE001 - one failed source must not break the page
        return {
            "id": source_id,
            "name": name,
            "category": category,
            "group": group,
            "ok": False,
            "status": "error",
            "error": str(exc),
            "updated_at": "",
            "items": [],
        }


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def child_text(node: ET.Element, *names: str) -> str:
    for child in list(node):
        if local_name(child.tag) in names:
            if child.text and child.text.strip():
                return child.text.strip()
    return ""


def link_from_atom(entry: ET.Element) -> str:
    fallback = ""
    for child in list(entry):
        if local_name(child.tag) != "link":
            continue
        href = str(child.attrib.get("href") or "").strip()
        rel = str(child.attrib.get("rel") or "alternate")
        if href and rel == "alternate":
            return href
        if href and not fallback:
            fallback = href
    return fallback


def parse_feed(content: bytes) -> list[dict[str, Any]]:
    root = ET.fromstring(content)
    is_atom = local_name(root.tag) == "feed"
    target_type = "entry" if is_atom else "item"
    entries = [node for node in root.iter() if local_name(node.tag) == target_type]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        title = clean_text(child_text(entry, "title"), 180)
        if is_atom:
            item_url = link_from_atom(entry)
        else:
            item_url = clean_text(child_text(entry, "link"), 500)
        item_url = item_url.strip()
        if not title or not item_url.startswith(("http://", "https://")):
            continue
        key = title.casefold()
        if key in seen:
            continue
        seen.add(key)
        published = normalize_date(
            child_text(entry, "pubdate", "published", "updated", "date")
        )
        summary = clean_text(
            child_text(entry, "description", "summary", "content", "encoded"),
            360,
        )
        items.append(
            {
                "id": str(len(items)),
                "title": title,
                "url": item_url,
                "published_at": published,
                "summary": summary,
            }
        )
    return items[:40]


def fetch_feed(definition: tuple[str, str, str]) -> dict[str, Any]:
    feed_id, name, url = definition
    try:
        items = parse_feed(fetch_bytes(url))
        return {
            "id": feed_id,
            "name": name,
            "url": url,
            "ok": bool(items),
            "status": "success" if items else "empty",
            "items": items,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "id": feed_id,
            "name": name,
            "url": url,
            "ok": False,
            "status": "error",
            "error": str(exc),
            "items": [],
        }


def build_snapshot() -> dict[str, Any]:
    sources: list[dict[str, Any]] = [{}] * len(SOURCES)
    feeds: list[dict[str, Any]] = [{}] * len(FEEDS)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        source_jobs = [pool.submit(fetch_newsnow_source, item) for item in SOURCES]
        feed_jobs = [pool.submit(fetch_feed, item) for item in FEEDS]
        for index, job in enumerate(source_jobs):
            sources[index] = job.result()
        for index, job in enumerate(feed_jobs):
            feeds[index] = job.result()

    hot_items = sum(len(source["items"]) for source in sources)
    rss_items = sum(len(feed["items"]) for feed in feeds)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "static_public_snapshot",
        "notice": (
            "公开版展示自动采集与信号索引；完整生成式 AI 研判在本机安装版中运行。"
        ),
        "stats": {
            "sources_total": len(sources),
            "sources_ok": sum(1 for source in sources if source["ok"]),
            "feeds_total": len(feeds),
            "feeds_ok": sum(1 for feed in feeds if feed["ok"]),
            "hot_items": hot_items,
            "rss_items": rss_items,
        },
        "sources": sources,
        "feeds": feeds,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--fail-if-empty",
        action="store_true",
        help="Fail when no source contains usable items",
    )
    args = parser.parse_args()
    snapshot = build_snapshot()
    if args.fail_if_empty:
        usable = int(snapshot["stats"]["sources_ok"]) + int(snapshot["stats"]["feeds_ok"])
        if usable == 0:
            raise SystemExit("no usable intelligence sources were fetched")
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(
        "intelligence: "
        f"sources {snapshot['stats']['sources_ok']}/{snapshot['stats']['sources_total']}, "
        f"feeds {snapshot['stats']['feeds_ok']}/{snapshot['stats']['feeds_total']}, "
        f"items {snapshot['stats']['hot_items'] + snapshot['stats']['rss_items']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
