#!/usr/bin/env python3
"""Pre-translate the first visible static world-news records."""

from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path


def clean(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()[:480]


def translate(text: str) -> str | None:
    if not text:
        return None
    query = urllib.parse.urlencode({"q": text, "langpair": "en|zh-CN"})
    request = urllib.request.Request(
        f"https://api.mymemory.translated.net/get?{query}",
        headers={"User-Agent": "WORLD-WATCH-static/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            payload = json.loads(response.read(500_000))
        translated = clean(payload.get("responseData", {}).get("translatedText"))
        if payload.get("responseStatus") != 200 or not translated:
            return None
        if "MYMEMORY WARNING" in translated.upper():
            return None
        return translated
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("news_json")
    parser.add_argument("social_json")
    parser.add_argument("--cache", default=".cache/world-translations.json")
    args = parser.parse_args()

    news_path = Path(args.news_json)
    social_path = Path(args.social_json)
    cache_path = Path(args.cache)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cache = {}
    seed_path = Path(__file__).with_name("manual-translations.json")
    seed_items = []
    try:
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        if isinstance(seed, dict):
            seed_items = list(seed.items())
            cache.update(seed)
    except (OSError, json.JSONDecodeError):
        pass

    news = json.loads(news_path.read_text(encoding="utf-8"))
    social = json.loads(social_path.read_text(encoding="utf-8"))
    sorted_clusters = sorted(
        news.get("clusters", []),
        key=lambda item: (
            item.get("source_count", 0),
            item.get("score", 0),
            item.get("published", ""),
        ),
        reverse=True,
    )
    region_queues = {
        region: []
        for region in (
            "Global",
            "Europe",
            "Middle East",
            "Americas",
            "Africa",
            "Asia-Pacific",
        )
    }
    for cluster in sorted_clusters[1:]:
        region_queues.setdefault(cluster.get("region", "Global"), []).append(cluster)
    clusters = sorted_clusters[:1]
    remaining = max(0, len(sorted_clusters) - 1)
    while remaining:
        for region in region_queues:
            queue = region_queues[region]
            if queue:
                clusters.append(queue.pop(0))
                remaining -= 1
    clusters = clusters[:40]
    social_items = social.get("items", [])[:32]

    fields = []
    for cluster in clusters:
        fields.append((cluster, "title", "title_zh"))
        fields.append((cluster, "summary", "summary_zh"))
        for article in cluster.get("articles", [])[:3]:
            fields.append((article, "title", "title_zh"))
    for item in social_items:
        fields.append((item, "title", "title_zh"))
        fields.append((item, "summary", "summary_zh"))

    targets = []
    for target, source_key, translated_key in fields:
        source = clean(target.get(source_key, ""))
        if not source:
            continue
        targets.append((source, target, translated_key))

    def cached_translation(source: str) -> str | None:
        exact = cache.get(source)
        if exact:
            return exact
        for seed_source, translated in seed_items:
            if len(seed_source) >= 20 and (
                source.startswith(seed_source) or seed_source.startswith(source)
            ):
                return translated
        return None

    pending_sources = list(
        dict.fromkeys(source for source, _, _ in targets if not cached_translation(source))
    )
    total = len(pending_sources)
    print(f"translating {total} new strings")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        translated_values = list(pool.map(translate, pending_sources))
    for source, translated in zip(pending_sources, translated_values):
        if translated:
            cache[source] = translated
    for source, target, translated_key in targets:
        translated = cached_translation(source)
        if translated:
            target[translated_key] = translated

    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    news_path.write_text(json.dumps(news, ensure_ascii=False), encoding="utf-8")
    social_path.write_text(json.dumps(social, ensure_ascii=False), encoding="utf-8")
    failed = sum(1 for value in translated_values if not value)
    print(f"saved translations: {len(translated_values) - failed}, failed: {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
