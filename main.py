import os
import json
import time
import logging
import requests
from pathlib import Path
from urllib.parse import quote

# South Graphics v1.1 — Openverse + Wikimedia Commons
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()
MAX_POSTS_PER_RUN = int(os.getenv("MAX_POSTS_PER_RUN", "3"))

TELEGRAM_API = "https://api.telegram.org/bot{}/{}"
OPENVERSE_API = "https://api.openverse.org/v1/images/"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
DB_FILE = Path("published.json")

CATEGORIES = [
    ("Poster design", "poster design"),
    ("Typography", "typography graphic design"),
    ("Packaging design", "packaging design"),
    ("Visual identity", "visual identity branding logo"),
    ("Editorial design", "editorial graphic design"),
    ("3D graphic design", "3D graphic design"),
]

# Only licenses that permit redistribution and adaptation, including commercial use.
OPENVERSE_LICENSES = "cc0,pd,by,by-sa"
ALLOWED_COMMONS_LICENSES = (
    "cc0", "cc-by", "cc by", "cc-by-sa", "cc by-sa",
    "public domain", "public-domain", "pd-"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("south-graphics")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "SouthGraphicsBot/1.1 (automated design inspiration publisher)"})


def load_published():
    if not DB_FILE.exists():
        return set()
    try:
        data = json.loads(DB_FILE.read_text(encoding="utf-8"))
        return set(data if isinstance(data, list) else [])
    except (json.JSONDecodeError, OSError):
        log.warning("Could not read published.json; starting with an empty history.")
        return set()


def save_published(items):
    DB_FILE.write_text(
        json.dumps(sorted(items), ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def telegram_send_photo(image_url, caption):
    response = SESSION.post(
        TELEGRAM_API.format(BOT_TOKEN, "sendPhoto"),
        data={"chat_id": CHANNEL_ID, "photo": image_url, "caption": caption[:1024]},
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload


def html_to_text(value):
    import re
    from html import unescape
    return unescape(re.sub(r"<[^>]+>", "", value or "")).strip()


def commons_search(query, limit=20):
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": 6,
        "gsrlimit": limit,
        "prop": "imageinfo",
        "iiprop": "url|extmetadata",
        "iiurlwidth": 1600,
    }
    response = SESSION.get(COMMONS_API, params=params, timeout=30)
    response.raise_for_status()
    pages = response.json().get("query", {}).get("pages", {})
    for page in pages.values():
        info = page.get("imageinfo", [{}])[0]
        metadata = info.get("extmetadata", {})
        license_name = html_to_text(metadata.get("LicenseShortName", {}).get("value", "")).lower()
        usage_terms = html_to_text(metadata.get("UsageTerms", {}).get("value", "")).lower()
        combined = f"{license_name} {usage_terms}"
        if any(term in combined for term in ("noncommercial", "non-commercial", "no derivatives", "no-derivatives", "cc by-nc", "cc by-nd")):
            continue
        if not any(term in combined for term in ALLOWED_COMMONS_LICENSES):
            continue

        page_title = page.get("title", "File")
        source_url = "https://commons.wikimedia.org/wiki/" + quote(page_title.replace(" ", "_"))
        yield {
            "id": f"commons:{page.get('pageid')}",
            "title": page_title.replace("File:", ""),
            "image_url": info.get("thumburl") or info.get("url"),
            "creator": html_to_text(metadata.get("Artist", {}).get("value", "")) or "Not specified",
            "license": license_name or "See source page",
            "source_url": source_url,
            "category_source": "Wikimedia Commons",
        }


def openverse_search(query, limit=20):
    params = {
        "q": query,
        "page_size": min(limit, 20),
        "license": OPENVERSE_LICENSES,
        "mature": "false",
        "filter_dead": "true",
    }
    response = SESSION.get(OPENVERSE_API, params=params, timeout=30)
    response.raise_for_status()
    payload = response.json()

    for item in payload.get("results", []):
        license_code = (item.get("license") or "").lower()
        # Defensive check: do not accept NC or ND variants.
        if "nc" in license_code or "nd" in license_code:
            continue
        image_url = item.get("thumbnail") or item.get("url")
        source_url = item.get("foreign_landing_url") or item.get("detail_url")
        if not image_url or not source_url:
            continue
        yield {
            "id": f"openverse:{item.get('id')}",
            "title": item.get("title") or "Untitled design",
            "image_url": image_url,
            "creator": item.get("creator") or "Not specified",
            "license": " ".join(filter(None, [license_code.upper(), item.get("license_version")])),
            "source_url": source_url,
            "category_source": "Openverse",
        }


def build_caption(category, item):
    title = html_to_text(item.get("title")) or "Design inspiration"
    creator = html_to_text(item.get("creator")) or "Not specified"
    license_name = html_to_text(item.get("license")) or "See source page"
    source_url = item.get("source_url", "")
    return (
        f"🎨 {category}\n\n"
        f"{title}\n\n"
        f"👤 Creator: {creator}\n"
        f"📄 License: {license_name}\n"
        f"📚 Source: {item.get('category_source', '')}\n"
        f"🔗 Original work: {source_url}\n\n"
        f"South Graphics | Design inspiration"
    )


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Add it in GitHub Secrets.")

    published = load_published()
    posted = 0

    for category, query in CATEGORIES:
        if posted >= MAX_POSTS_PER_RUN:
            break

        # Search both sources; Openverse is tried first, then Commons.
        candidates = []
        for source_name, search_function in (
            ("Openverse", openverse_search),
            ("Wikimedia Commons", commons_search),
        ):
            try:
                candidates.extend(list(search_function(query)))
            except requests.RequestException as exc:
                log.warning("%s search failed for '%s': %s", source_name, query, exc)
            except Exception:
                log.exception("%s returned an unexpected error for '%s'.", source_name, query)

        for item in candidates:
            if posted >= MAX_POSTS_PER_RUN:
                break
            item_id = item.get("id")
            image_url = item.get("image_url")
            if not item_id or item_id in published or not image_url:
                continue

            try:
                telegram_send_photo(image_url, build_caption(category, item))
                published.add(item_id)
                save_published(published)
                posted += 1
                log.info("Published from %s: %s", item.get("category_source"), item.get("title"))
                time.sleep(2)
            except Exception:
                log.exception("Could not publish: %s", item.get("title"))

    log.info("Finished. Published %s post(s).", posted)


if __name__ == "__main__":
    main()
