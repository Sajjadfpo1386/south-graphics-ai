import os
import json
import time
import logging
import html
import mimetypes
import re
import random
from io import BytesIO

import requests
from translator import translate_text
from categorizer import categorize

VERSION = "1.9"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()

HISTORY_FILE = "published.json"
OPENVERSE_URL = "https://api.openverse.org/v1/images/"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"

MAX_POSTS_PER_RUN = max(1, min(10, int(os.getenv("MAX_POSTS_PER_RUN", "10"))))
MAX_PER_CATEGORY_PER_RUN = 3

POST_DELAY_SECONDS = 1.2
REQUEST_TIMEOUT = 30
DISCOVERY_TIMEOUT = 12

MAX_IMAGE_BYTES = 9_500_000
MAX_CANDIDATES_PER_QUERY = 12

MIN_IMAGE_WIDTH = 500
MIN_IMAGE_HEIGHT = 350
MIN_IMAGE_AREA = 350_000
MIN_ASPECT_RATIO = 0.35
MAX_ASPECT_RATIO = 3.2

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("south-graphics")

SEARCH_TERMS = [
    "graphic design poster",
    "logo visual identity design",
    "typography poster",
    "packaging design",
    "editorial illustration",
    "brand identity",
    "minimal poster design",
    "book cover graphic design",
    "illustration design",
    "3d typography",
    "album cover design",
    "infographic design",
    "print design",
    "geometric graphic design",
    "art direction graphic design",
    "Japanese graphic design",
    "Swiss style poster",
    "experimental typography",
]

ALLOWED_OPENVERSE_LICENSES = {"cc0", "pdm", "by", "by-sa"}


# --------------------------------------------------
# HISTORY
# --------------------------------------------------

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
        json.dump(
            sorted(history),
            f,
            ensure_ascii=False,
            indent=2
        )

    os.replace(tmp, HISTORY_FILE)


# --------------------------------------------------
# TEXT CLEANING
# --------------------------------------------------

def clean(value):
    text = str(value or "")

    text = re.sub(
        r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>",
        " ",
        text
    )

    text = re.sub(r"(?s)<[^>]*>", " ", text)

    for _ in range(2):
        decoded = html.unescape(text)

        if decoded == text:
            break

        text = decoded

    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def clean_title(value):
    title = clean(value)

    # Remove common image extensions.
    title = re.sub(
        r"\.(jpg|jpeg|png|gif|webp|svg|tif|tiff|bmp)$",
        "",
        title,
        flags=re.IGNORECASE
    )

    # Remove excessive separators.
    title = re.sub(r"[_]+", " ", title)
    title = re.sub(r"\s+", " ", title)

    return title.strip(" -_.")


def good_description(value):
    text = clean(value)

    if len(text) < 35:
        return False

    if len(text) > 3000:
        return False

    lower = text.lower()

    bad_phrases = [
        "no description",
        "no information",
        "not available",
        "unknown description",
        "upload your own",
        "click here",
        "all rights reserved",
        "wikimedia commons",
        "public domain",
    ]

    if any(phrase in lower for phrase in bad_phrases):
        return False

    if len(set(text)) < 8:
        return False

    words = text.split()

    if len(words) >= 5 and len(set(words)) <= 2:
        return False

    return True


def translate_safely(value):
    text = clean(value)

    if not text:
        return ""

    try:
        translated = clean(translate_text(text))

        if not translated:
            return ""

        if len(translated) < 2:
            return ""

        return translated

    except Exception as exc:
        log.warning("Translation failed: %s", exc)
        return ""


# --------------------------------------------------
# IMAGE QUALITY
# --------------------------------------------------

def image_dimensions_ok(width, height):
    try:
        width = int(width)
        height = int(height)
    except (TypeError, ValueError):
        return True

    if width <= 0 or height <= 0:
        return False

    if width < MIN_IMAGE_WIDTH:
        return False

    if height < MIN_IMAGE_HEIGHT:
        return False

    if width * height < MIN_IMAGE_AREA:
        return False

    ratio = width / height

    if ratio < MIN_ASPECT_RATIO:
        return False

    if ratio > MAX_ASPECT_RATIO:
        return False

    return True


def image_quality_score(item):
    try:
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
    except (TypeError, ValueError):
        width = 0
        height = 0

    if width <= 0 or height <= 0:
        return 0

    resolution = width * height

    score = min(resolution / 1_000_000, 20)

    title = clean(item.get("title"))
    description = clean(item.get("description"))

    if len(title) > 12:
        score += 3

    if good_description(description):
        score += 3

    if clean(item.get("creator")) not in ("", "نامشخص"):
        score += 2

    return score


# --------------------------------------------------
# LICENSE
# --------------------------------------------------

def acceptable_license(value):
    lic = clean(value).lower()

    if not lic:
        return False

    forbidden = (
        "by-nc",
        "by-nd",
        "noncommercial",
        "non-commercial",
        "no derivatives",
    )

    if any(x in lic for x in forbidden):
        return False

    if lic in ALLOWED_OPENVERSE_LICENSES:
        return True

    normalized = re.sub(r"[^a-z0-9]+", "", lic)

    if normalized in {
        "cc0",
        "pdm",
        "publicdomain",
        "publicdomainmark",
    }:
        return True

    if re.match(r"^cc0[0-9]+$", normalized):
        return True

    if re.match(r"^ccby(?:sa)?(?:[0-9.]*)$", normalized):
        return True

    return (
        lic.startswith("https://creativecommons.org/publicdomain/")
        or (
            lic.startswith("https://creativecommons.org/licenses/by/")
            and "/by-nc" not in lic
            and "/by-nd" not in lic
        )
    )


# --------------------------------------------------
# OPENVERSE
# --------------------------------------------------

def make_openverse_item(item, query):
    license_code = clean(item.get("license")).lower()

    if license_code not in ALLOWED_OPENVERSE_LICENSES:
        return None

    width = item.get("width")
    height = item.get("height")

    if not image_dimensions_ok(width, height):
        return None

    item_id = "openverse:" + str(item.get("id", ""))

    image_url = (
        clean(item.get("url"))
        or clean(item.get("thumbnail"))
    )

    if item_id.endswith(":") or not image_url:
        return None

    title = clean_title(item.get("title"))

    if not title:
        return None

    return {
        "id": item_id,
        "title": title,
        "description": clean(item.get("description")),
        "creator": clean(item.get("creator")) or "نامشخص",
        "license": clean(item.get("license")) + (
            (" " + clean(item.get("license_version")))
            if item.get("license_version")
            else ""
        ),
        "source_url": (
            clean(item.get("foreign_landing_url"))
            or image_url
        ),
        "image_url": image_url,
        "source": "Openverse",
        "query": query,
        "width": width,
        "height": height,
    }


def openverse_search_many(query, history):
    params = {
        "q": query,
        "page_size": 20,
        "page": 1,
    }

    response = requests.get(
        OPENVERSE_URL,
        params=params,
        timeout=DISCOVERY_TIMEOUT,
        headers={
            "User-Agent": "SouthGraphicsBot/1.9"
        },
    )

    response.raise_for_status()

    found = []

    for raw in response.json().get("results", []):
        item = make_openverse_item(raw, query)

        if item and item["id"] not in history:
            found.append(item)

        if len(found) >= MAX_CANDIDATES_PER_QUERY:
            break

    return found


# --------------------------------------------------
# WIKIMEDIA COMMONS
# --------------------------------------------------

def commons_search_many(query, history):
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": "filetype:bitmap " + query,
        "gsrnamespace": 6,
        "gsrlimit": 50,
        "prop": "imageinfo",
        "iiprop": "url|extmetadata",
        "iiurlwidth": 1600,
    }

    response = requests.get(
        COMMONS_URL,
        params=params,
        timeout=DISCOVERY_TIMEOUT,
        headers={
            "User-Agent": "SouthGraphicsBot/1.9 (graphic design discovery)"
        },
    )

    response.raise_for_status()

    pages = response.json().get(
        "query", {}
    ).get("pages", {})

    found = []

    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})

        width = info.get("width")
        height = info.get("height")

        if not image_dimensions_ok(width, height):
            continue

        license_name = clean(
            (meta.get("LicenseShortName") or {}).get("value")
        )

        license_url = clean(
            (meta.get("LicenseUrl") or {}).get("value")
        )

        pid = "commons:" + str(page.get("pageid", ""))

        if pid in history:
            continue

        if not acceptable_license(license_name or license_url):
            continue

        image_url = clean(
            info.get("thumburl") or info.get("url")
        )

        if not image_url:
            continue

        title = clean_title(
            page.get("title", "").replace("File:", "")
        )

        if not title:
            continue

        source_title = page.get("title", "").replace(" ", "_")

        found.append({
            "id": pid,
            "title": title,
            "description": clean(
                (meta.get("ImageDescription") or {}).get("value")
            ),
            "creator": clean(
                (meta.get("Artist") or {}).get("value")
            ) or "نامشخص",
            "license": (
                license_name
                or license_url
                or "مجوز آزاد"
            ),
            "source_url": (
                "https://commons.wikimedia.org/wiki/"
                + requests.utils.quote(source_title)
            ),
            "image_url": image_url,
            "source": "Wikimedia Commons",
            "query": query,
            "width": width,
            "height": height,
        })

        if len(found) >= MAX_CANDIDATES_PER_QUERY:
            break

    return found


# --------------------------------------------------
# COLLECT CANDIDATES
# --------------------------------------------------

def collect_candidates(history):
    candidates = {}

    terms = SEARCH_TERMS[:]
    random.shuffle(terms)

    for query in terms:
        if len(candidates) >= 120:
            break

        try:
            items = openverse_search_many(
                query,
                history | set(candidates)
            )

            for item in items:
                candidates.setdefault(item["id"], item)

            log.info(
                "Openverse '%s': %d eligible candidates",
                query,
                len(items)
            )

        except Exception as exc:
            log.warning(
                "Openverse error for '%s': %s",
                query,
                exc
            )

        try:
            items = commons_search_many(
                query,
                history | set(candidates)
            )

            for item in items:
                candidates.setdefault(item["id"], item)

            log.info(
                "Wikimedia '%s': %d eligible candidates",
                query,
                len(items)
            )

        except Exception as exc:
            log.warning(
                "Commons error for '%s': %s",
                query,
                exc
            )

    pool = list(candidates.values())

    # Prefer higher-resolution images and richer metadata.
    pool.sort(
        key=image_quality_score,
        reverse=True
    )

    # Shuffle groups with equal quality to avoid fixed ordering.
    random.shuffle(pool)

    pool.sort(
        key=image_quality_score,
        reverse=True
    )

    log.info(
        "Collected %d unique eligible candidates.",
        len(pool)
    )

    return pool


# --------------------------------------------------
# DOWNLOAD IMAGE
# --------------------------------------------------

def download_image(image_url):
    response = requests.get(
        image_url,
        timeout=REQUEST_TIMEOUT,
        stream=True,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; SouthGraphicsBot/1.9)"
        },
    )

    response.raise_for_status()

    content_type = response.headers.get(
        "Content-Type", ""
    ).split(";")[0].lower()

    if not content_type.startswith("image/"):
        raise ValueError(
            "URL did not return an image: "
            + (content_type or "unknown")
        )

    content = bytearray()

    for chunk in response.iter_content(
        chunk_size=64 * 1024
    ):
        if chunk:
            content.extend(chunk)

            if len(content) > MAX_IMAGE_BYTES:
                raise ValueError(
                    "Image exceeds Telegram upload size limit."
                )

    if not content:
        raise ValueError("Downloaded image is empty.")

    ext = mimetypes.guess_extension(content_type) or ".jpg"

    if ext == ".jpe":
        ext = ".jpg"

    return BytesIO(content), ext


# --------------------------------------------------
# CAPTION
# --------------------------------------------------

def build_caption(item, category):
    title_en = clean_title(item.get("title"))
    desc_en = clean(item.get("description"))

    title_fa = translate_safely(title_en)

    title = (
        title_fa
        or title_en
        or "اثر گرافیکی"
    )

    description = ""

    # Only translate descriptions that contain useful information.
    if good_description(desc_en):
        desc_fa = translate_safely(desc_en)

        if good_description(desc_fa):
            description = desc_fa

    if description:
        description = description[:220].rstrip()

        if len(desc_fa) > 220:
            description = description.rsplit(" ", 1)[0] + "…"

    creator = clean(
        item.get("creator")
    ) or "نامشخص"

    license_name = clean(
        item.get("license")
    ) or "مجوز ثبت نشده"

    source = clean(
        item.get("source")
    ) or "منبع نامشخص"

    source_url = clean(
        item.get("source_url")
    )

    parts = [
        f"🎨 <b>{html.escape(title)}</b>",
        f"🏷 {html.escape(category)}",
    ]

    if description:
        parts.append(
            f"📝 {html.escape(description)}"
        )

    parts.extend([
        f"👤 پدیدآورنده: {html.escape(creator)}",
        (
            f"📜 {html.escape(license_name)}"
            f" | {html.escape(source)}"
        ),
    ])

    if source_url:
        parts.append(
            f'🔗 <a href="{html.escape(source_url, quote=True)}">'
            "مشاهده اثر اصلی</a>"
        )

    parts.append(
        "#SouthGraphics #طراحی_گرافیک"
    )

    return "\n".join(parts)[:1000]


# --------------------------------------------------
# TELEGRAM PUBLISH
# --------------------------------------------------

def publish_photo(item, caption):
    image_file, extension = download_image(
        item["image_url"]
    )

    image_file.seek(0)

    url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    )

    response = requests.post(
        url,
        data={
            "chat_id": CHANNEL_ID,
            "caption": caption,
            "parse_mode": "HTML",
        },
        files={
            "photo": (
                f"south_graphics{extension}",
                image_file,
                "application/octet-stream",
            )
        },
        timeout=90,
    )

    if not response.ok:
        raise RuntimeError(
            f"Telegram error {response.status_code}: "
            f"{response.text[:500]}"
        )

    payload = response.json()

    if not payload.get("ok"):
        raise RuntimeError(
            f"Telegram API error: {payload}"
        )

    return payload


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN secret is missing."
        )

    if not CHANNEL_ID:
        raise RuntimeError(
            "CHANNEL_ID is missing."
        )

    history = load_history()

    candidates = collect_candidates(history)

    published_this_run = 0
    failed = 0

    category_counts = {}

    for item in candidates:
        if published_this_run >= MAX_POSTS_PER_RUN:
            break

        if item["id"] in history:
            continue

        query = item.get("query") or "graphic design"

        try:
            category = clean(
                categorize(
                    query,
                    item["title"],
                    item["description"]
                )
            ) or "طراحی گرافیک"

            # Keep category distribution balanced.
            if category_counts.get(category, 0) >= MAX_PER_CATEGORY_PER_RUN:
                continue

            caption = build_caption(
                item,
                category
            )

            publish_photo(
                item,
                caption
            )

            history.add(item["id"])
            save_history(history)

            published_this_run += 1
            category_counts[category] = (
                category_counts.get(category, 0) + 1
            )

            log.info(
                "Published %d/%d: %s | Category: %s | Source: %s",
                published_this_run,
                MAX_POSTS_PER_RUN,
                item["title"],
                category,
                item["source"],
            )

            if published_this_run < MAX_POSTS_PER_RUN:
                time.sleep(POST_DELAY_SECONDS)

        except Exception as exc:
            failed += 1

            log.exception(
                "Publish failed for '%s': %s",
                item.get("title", "Unknown"),
                exc
            )

    log.info(
        "Run complete. Published %d posts; "
        "%d candidates collected; %d failures; categories: %s",
        published_this_run,
        len(candidates),
        failed,
        category_counts,
    )

    if published_this_run < MAX_POSTS_PER_RUN:
        log.warning(
            "Only %d eligible items could be published; target was %d.",
            published_this_run,
            MAX_POSTS_PER_RUN,
        )


if __name__ == "__main__":
    main()
