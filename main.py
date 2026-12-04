import os
import json
import time
import logging
import html
import requests
from translator import translate_text
from categorizer import categorize
from portfolio_publisher import publish_portfolio

VERSION = "1.3"
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()
HISTORY_FILE = "published.json"
OPENVERSE_URL = "https://api.openverse.org/v1/images/"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("south-graphics")

SEARCH_TERMS = [
    "graphic design poster",
    "logo visual identity design",
    "typography graphic design",
    "packaging design",
    "3d graphic design",
    "illustration editorial design",
]

ALLOWED_LICENSES = {"cc0", "pd", "by", "by-sa", "public domain", "cc by", "cc by-sa"}

def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data if isinstance(data, list) else [])
    except (FileNotFoundError, json.JSONDecodeError):
        return set()

def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(history), f, ensure_ascii=False, indent=2)

def clean(value):
    return " ".join(html.unescape(str(value or "")).split()).strip()

def acceptable_license(value):
    lic = clean(value).lower()
    if not lic or "nc" in lic or "nd" in lic:
        return False
    return lic in ALLOWED_LICENSES or lic.startswith("https://creativecommons.org/publicdomain/") or lic.startswith("https://creativecommons.org/licenses/by/")

def openverse_search(query, history):
    params = {
        "q": query,
        "page_size": 20,
        "license": "cc0,pd,by,by-sa",
        "mature": "false",
        "filter_dead": "true",
    }
    response = requests.get(OPENVERSE_URL, params=params, timeout=25, headers={"User-Agent": "SouthGraphicsBot/1.2"})
    response.raise_for_status()
    results = response.json().get("results", [])
    for item in results:
        item_id = "openverse:" + str(item.get("id", ""))
        license_code = clean(item.get("license")).lower()
        if not item_id.endswith(":") and item_id not in history and acceptable_license(license_code):
            image_url = item.get("thumbnail") or item.get("url")
            if image_url:
                return {
                    "id": item_id,
                    "title": clean(item.get("title")) or query,
                    "description": clean(item.get("description")),
                    "creator": clean(item.get("creator")) or "نامشخص",
                    "license": clean(item.get("license")),
                    "source_url": clean(item.get("foreign_landing_url")) or clean(item.get("url")),
                    "image_url": image_url,
                    "source": "Openverse",
                }
    return None

def commons_search(query, history):
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": "filetype:bitmap " + query, "gsrnamespace": 6,
        "gsrlimit": 20, "prop": "imageinfo", "iiprop": "url|extmetadata",
    }
    response = requests.get(COMMONS_URL, params=params, timeout=25, headers={"User-Agent": "SouthGraphicsBot/1.2"})
    response.raise_for_status()
    pages = response.json().get("query", {}).get("pages", {})
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        license_name = clean((meta.get("LicenseShortName") or {}).get("value"))
        license_url = clean((meta.get("LicenseUrl") or {}).get("value"))
        pid = "commons:" + str(page.get("pageid", ""))
        if pid in history or not acceptable_license(license_name.lower()):
            continue
        image_url = info.get("thumburl") or info.get("url")
        if image_url:
            return {
                "id": pid,
                "title": clean(page.get("title", "").replace("File:", "")),
                "description": clean((meta.get("ImageDescription") or {}).get("value")),
                "creator": clean((meta.get("Artist") or {}).get("value")) or "نامشخص",
                "license": license_name or license_url,
                "source_url": "https://commons.wikimedia.org/wiki/" + requests.utils.quote(page.get("title", "").replace(" ", "_")),
                "image_url": image_url,
                "source": "Wikimedia Commons",
            }
    return None

def get_candidate(query, history):
    try:
        item = openverse_search(query, history)
        if item:
            return item
    except Exception as exc:
        log.warning("Openverse error: %s", exc)
    try:
        return commons_search(query, history)
    except Exception as exc:
        log.warning("Commons error: %s", exc)
    return None

def build_caption(item, category):
    title_en = item["title"]
    desc_en = item["description"] or f"A graphic design work related to {category}."
    title_fa = translate_text(title_en)
    desc_fa = translate_text(desc_en)
    category_fa = category
    creator = item["creator"]
    # Keep the original title as a reference when it is not already Persian.
    parts = [
        f"🎨 <b>{html.escape(title_fa or title_en)}</b>",
        f"🏷 <b>دسته‌بندی:</b> {html.escape(category_fa)}",
    ]
    if title_fa and title_en.lower() != title_fa.lower():
        parts.append(f"🔎 <b>عنوان اصلی:</b> {html.escape(title_en)}")
    if desc_fa:
        parts.append(f"\n📝 <b>معرفی اثر:</b>\n{html.escape(desc_fa[:650])}")
    parts.extend([
        f"\n👤 <b>طراح / پدیدآورنده:</b> {html.escape(creator)}",
        f"📜 <b>مجوز:</b> {html.escape(item['license'])}",
        f"🌐 <b>منبع:</b> {html.escape(item['source'])}",
        f"🔗 <a href=\"{html.escape(item['source_url'], quote=True)}\">مشاهده اثر اصلی</a>",
        "\n✨ ایده بگیر، یاد بگیر و خلاقیتت را گسترش بده.",
        "\n#SouthGraphics #طراحی_گرافیک",
    ])
    caption = "\n".join(parts)
    return caption[:1000]

def publish_photo(item, caption):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    response = requests.post(
        url,
        data={"chat_id": CHANNEL_ID, "photo": item["image_url"], "caption": caption, "parse_mode": "HTML"},
        timeout=60,
    )
    if not response.ok:
        raise RuntimeError(f"Telegram error {response.status_code}: {response.text[:500]}")
    return response.json()

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN secret is missing.")
    if not CHANNEL_ID:
        raise RuntimeError("CHANNEL_ID is missing.")
    # Publish one queued Behance/Dribbble portfolio introduction when available.
    # If the queue is empty (or no eligible link succeeds), fall back to image sources.
    if publish_portfolio(BOT_TOKEN, CHANNEL_ID):
        return

    history = load_history()
    for query in SEARCH_TERMS:
        item = get_candidate(query, history)
        if not item:
            log.info("No suitable item for query: %s", query)
            continue
        category = categorize(query, item["title"], item["description"])
        caption = build_caption(item, category)
        try:
            publish_photo(item, caption)
            history.add(item["id"])
            save_history(history)
            log.info("Published: %s (%s)", item["title"], item["source"])
            return
        except Exception as exc:
            log.exception("Publish failed: %s", exc)
            # Try next category if Telegram cannot fetch this image.
    log.warning("No image was published in this run.")

if __name__ == "__main__":
    main()
