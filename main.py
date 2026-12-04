import os
import json
import time
import logging
import requests
from pathlib import Path

# South Graphics — automated, license-aware design inspiration publisher
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()
MAX_POSTS_PER_RUN = int(os.getenv("MAX_POSTS_PER_RUN", "3"))
API_URL = "https://api.telegram.org/bot{}/{}"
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

ALLOWED_LICENSES = (
    "cc0", "cc-by", "cc-by-sa", "public domain",
    "public-domain", "pd-", "copyrighted free use"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("south-graphics")


def load_published():
    if not DB_FILE.exists():
        return set()
    try:
        data = json.loads(DB_FILE.read_text(encoding="utf-8"))
        return set(data if isinstance(data, list) else [])
    except (json.JSONDecodeError, OSError):
        return set()


def save_published(items):
    DB_FILE.write_text(
        json.dumps(sorted(items), ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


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
    response = requests.get(
        COMMONS_API,
        params=params,
        headers={"User-Agent": "SouthGraphicsBot/1.0 (educational design curation)"},
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("query", {}).get("pages", {}).values()


def metadata_value(metadata, key):
    item = metadata.get(key, {})
    return item.get("value", "") if isinstance(item, dict) else ""


def license_is_usable(metadata):
    license_name = metadata_value(metadata, "LicenseShortName").lower()
    usage_terms = metadata_value(metadata, "UsageTerms").lower()
    combined = f"{license_name} {usage_terms}"
    if any(x in combined for x in ("noncommercial", "non-commercial", "no derivatives", "no-derivatives", "cc by-nc", "cc by-nd")):
        return False
    return any(x in combined for x in ALLOWED_LICENSES)


def clean_html(value):
    import re
    value = re.sub(r"<[^>]+>", "", value or "")
    return value.replace("&amp;", "&").replace("&quot;", '"').strip()


def telegram_send_photo(image_url, caption):
    endpoint = API_URL.format(BOT_TOKEN, "sendPhoto")
    response = requests.post(
        endpoint,
        data={"chat_id": CHANNEL_ID, "photo": image_url, "caption": caption[:1024]},
        timeout=60,
    )
    if not response.ok:
        raise RuntimeError(f"Telegram API error: {response.text[:500]}")
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Add it in GitHub Secrets.")
    published = load_published()
    posted = 0

    for category, query in CATEGORIES:
        if posted >= MAX_POSTS_PER_RUN:
            break
        try:
            pages = list(commons_search(query))
        except Exception:
            log.exception("Commons search failed for %s", category)
            continue

        for page in pages:
            if posted >= MAX_POSTS_PER_RUN:
                break
            imageinfo = page.get("imageinfo", [{}])[0]
            metadata = imageinfo.get("extmetadata", {})
            file_page = "https://commons.wikimedia.org/wiki/" + page.get("title", "").replace(" ", "_")
            image_url = imageinfo.get("thumburl") or imageinfo.get("url")
            image_id = page.get("pageid")

            if not image_id or str(image_id) in published or not image_url:
                continue
            if not license_is_usable(metadata):
                continue

            title = page.get("title", "Graphic design reference").replace("File:", "")
            artist = clean_html(metadata_value(metadata, "Artist")) or "Not specified"
            license_name = clean_html(metadata_value(metadata, "LicenseShortName")) or "See source page"
            caption = (
                f"🎨 {category}\n\n"
                f"{title}\n\n"
                f"👤 Creator: {artist}\n"
                f"📄 License: {license_name}\n"
                f"🔗 Source: {file_page}\n\n"
                f"South Graphics | Design inspiration"
            )
            try:
                telegram_send_photo(image_url, caption)
                published.add(str(image_id))
                save_published(published)
                posted += 1
                log.info("Published: %s", title)
                time.sleep(2)
            except Exception:
                log.exception("Could not publish %s", title)

    log.info("Finished. Published %s post(s).", posted)


if __name__ == "__main__":
    main()
