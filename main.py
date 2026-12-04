import os
import json
import time
import logging
import html
import mimetypes
import re
from io import BytesIO

import requests
from translator import translate_text
from categorizer import categorize

VERSION = "1.5"
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()
HISTORY_FILE = "published.json"
OPENVERSE_URL = "https://api.openverse.org/v1/images/"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"
MAX_POSTS_PER_RUN = max(1, min(10, int(os.getenv("MAX_POSTS_PER_RUN", "10"))))
POST_DELAY_SECONDS = 1.2
REQUEST_TIMEOUT = 30
MAX_IMAGE_BYTES = 9_500_000

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("south-graphics")

SEARCH_TERMS = [
    "graphic design poster", "logo visual identity design", "typography poster",
    "packaging design", "editorial illustration", "brand identity",
    "minimal poster design", "book cover graphic design", "illustration design",
    "3d typography", "album cover design", "infographic design",
    "print design", "geometric graphic design", "art direction graphic design",
    "Japanese graphic design", "Swiss style poster", "experimental typography",
]

ALLOWED_OPENVERSE_LICENSES = {"cc0", "pdm", "by", "by-sa"}

def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data if isinstance(data, list) else [])
    except (FileNotFoundError, json.JSONDecodeError):
        return set()

def save_history(history):
    tmp = HISTORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sorted(history), f, ensure_ascii=False, indent=2)
    os.replace(tmp, HISTORY_FILE)

def clean(value):
    return " ".join(html.unescape(str(value or "")).split()).strip()

def acceptable_license(value):
    lic = clean(value).lower()
    if not lic or any(x in lic for x in ("by-nc", "by-nd", "noncommercial", "non-commercial", "no derivatives")):
        return False
    if lic in ALLOWED_OPENVERSE_LICENSES:
        return True
    # Wikimedia metadata commonly uses labels such as "CC BY-SA 4.0".
    normalized = re.sub(r"[^a-z0-9]+", "", lic)
    if normalized in {"cc0", "pdm", "publicdomain", "publicdomainmark"} or re.match(r"^cc0[0-9]+$", normalized):
        return True
    if re.match(r"^ccby(?:sa)?(?:[0-9.]*)$", normalized):
        return True
    return lic.startswith("https://creativecommons.org/publicdomain/") or (
        lic.startswith("https://creativecommons.org/licenses/by/") and "/by-nc" not in lic and "/by-nd" not in lic
    )

def openverse_search(query, history):
    # Openverse uses "pdm" (not "pd") for the Public Domain Mark.
    params = {
        "q": query, "page_size": 20,
        "license": "cc0,pdm,by,by-sa",
        "mature": "false", "filter_dead": "true",
    }
    response = requests.get(
        OPENVERSE_URL, params=params, timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": "SouthGraphicsBot/1.5 (educational graphic design channel)"},
    )
    if response.status_code == 400:
        # Retry without optional filters so a changed API filter does not stop discovery.
        log.warning("Openverse rejected filtered query; retrying with basic parameters.")
        response = requests.get(
            OPENVERSE_URL, params={"q": query, "page_size": 20, "license": "cc0,pdm,by,by-sa"},
            timeout=REQUEST_TIMEOUT, headers={"User-Agent": "SouthGraphicsBot/1.5"},
        )
    response.raise_for_status()
    for item in response.json().get("results", []):
        item_id = "openverse:" + str(item.get("id", ""))
        license_code = clean(item.get("license")).lower()
        if not item_id.endswith(":") and item_id not in history and license_code in ALLOWED_OPENVERSE_LICENSES:
            image_url = item.get("url") or item.get("thumbnail")
            if image_url:
                return {
                    "id": item_id,
                    "title": clean(item.get("title")) or query,
                    "description": clean(item.get("description")),
                    "creator": clean(item.get("creator")) or "نامشخص",
                    "license": clean(item.get("license")) + ((" " + clean(item.get("license_version"))) if item.get("license_version") else ""),
                    "source_url": clean(item.get("foreign_landing_url")) or clean(item.get("url")),
                    "image_url": image_url,
                    "source": "Openverse",
                }
    return None

def commons_search(query, history):
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": "filetype:bitmap " + query, "gsrnamespace": 6,
        "gsrlimit": 30, "prop": "imageinfo", "iiprop": "url|extmetadata",
        "iiurlwidth": 1600,
    }
    response = requests.get(
        COMMONS_URL, params=params, timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": "SouthGraphicsBot/1.5 (educational graphic design channel)"},
    )
    response.raise_for_status()
    pages = response.json().get("query", {}).get("pages", {})
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        license_name = clean((meta.get("LicenseShortName") or {}).get("value"))
        license_url = clean((meta.get("LicenseUrl") or {}).get("value"))
        pid = "commons:" + str(page.get("pageid", ""))
        if pid in history or not acceptable_license(license_name or license_url):
            continue
        image_url = info.get("thumburl") or info.get("url")
        if image_url:
            return {
                "id": pid,
                "title": clean(page.get("title", "").replace("File:", "")),
                "description": clean((meta.get("ImageDescription") or {}).get("value")),
                "creator": clean((meta.get("Artist") or {}).get("value")) or "نامشخص",
                "license": license_name or license_url or "مجوز آزاد",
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
        log.warning("Openverse error for '%s': %s", query, exc)
    try:
        return commons_search(query, history)
    except Exception as exc:
        log.warning("Commons error for '%s': %s", query, exc)
    return None

def download_image(image_url):
    response = requests.get(
        image_url, timeout=REQUEST_TIMEOUT, stream=True,
        headers={"User-Agent": "Mozilla/5.0 (compatible; SouthGraphicsBot/1.5)"},
    )
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
    if not content_type.startswith("image/"):
        raise ValueError(f"URL did not return an image (Content-Type: {content_type or 'unknown'})")
    content = bytearray()
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if chunk:
            content.extend(chunk)
            if len(content) > MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds Telegram photo upload size limit.")
    if not content:
        raise ValueError("Downloaded image is empty.")
    ext = mimetypes.guess_extension(content_type) or ".jpg"
    if ext == ".jpe":
        ext = ".jpg"
    return BytesIO(content), ext

def build_caption(item, category):
    title_en = item["title"]
    desc_en = item["description"] or f"A graphic design work related to {category}."
    title_fa = translate_text(title_en)
    desc_fa = translate_text(desc_en)
    parts = [
        f"🎨 <b>{html.escape(title_fa or title_en)}</b>",
        f"🏷 <b>دسته‌بندی:</b> {html.escape(category)}",
    ]
    if title_fa and title_en.lower() != title_fa.lower():
        parts.append(f"🔎 <b>عنوان اصلی:</b> {html.escape(title_en)}")
    if desc_fa:
        parts.append(f"\n📝 <b>معرفی اثر:</b>\n{html.escape(desc_fa[:550])}")
    parts.extend([
        f"\n👤 <b>طراح / پدیدآورنده:</b> {html.escape(item['creator'])}",
        f"📜 <b>مجوز:</b> {html.escape(item['license'])}",
        f"🌐 <b>منبع:</b> {html.escape(item['source'])}",
        f"🔗 <a href=\"{html.escape(item['source_url'], quote=True)}\">مشاهده اثر اصلی</a>",
        "\n✨ ایده بگیر، یاد بگیر و خلاقیتت را گسترش بده.",
        "\n#SouthGraphics #طراحی_گرافیک",
    ])
    return "\n".join(parts)[:1000]

def publish_photo(item, caption):
    image_file, extension = download_image(item["image_url"])
    image_file.seek(0)
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    response = requests.post(
        url,
        data={"chat_id": CHANNEL_ID, "caption": caption, "parse_mode": "HTML"},
        files={"photo": (f"south_graphics{extension}", image_file, "application/octet-stream")},
        timeout=90,
    )
    if not response.ok:
        raise RuntimeError(f"Telegram error {response.status_code}: {response.text[:500]}")
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN secret is missing.")
    if not CHANNEL_ID:
        raise RuntimeError("CHANNEL_ID is missing.")

    history = load_history()
    published_this_run = 0
    seen_this_run = set()

    for query in SEARCH_TERMS:
        if published_this_run >= MAX_POSTS_PER_RUN:
            break
        item = get_candidate(query, history | seen_this_run)
        if not item:
            log.info("No suitable item for query: %s", query)
            continue
        if item["id"] in history or item["id"] in seen_this_run:
            continue

        category = categorize(query, item["title"], item["description"])
        caption = build_caption(item, category)
        try:
            publish_photo(item, caption)
            history.add(item["id"])
            seen_this_run.add(item["id"])
            save_history(history)
            published_this_run += 1
            log.info("Published %d/%d: %s (%s)", published_this_run, MAX_POSTS_PER_RUN, item["title"], item["source"])
            if published_this_run < MAX_POSTS_PER_RUN:
                time.sleep(POST_DELAY_SECONDS)
        except Exception as exc:
            log.exception("Publish failed for '%s': %s", item["title"], exc)
            # Continue searching other queries if one image URL is unavailable.

    log.info("Run complete. Published %d posts.", published_this_run)
    if published_this_run == 0:
        log.warning("No new eligible images were published in this run.")

if __name__ == "__main__":
    main()
