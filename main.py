```python
import os
import json
import time
import logging
import html
import mimetypes
import re
import random
from io import BytesIO
from collections import defaultdict

import requests

from translator import translate_text
from categorizer import categorize
from publisher import publish_album
from license_checker import check_image_license


VERSION = "2.0"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()

HISTORY_FILE = "published.json"

OPENVERSE_URL = "https://api.openverse.org/v1/images/"
COMMONS_URL = "https://commons.wikimedia.org/w/api.php"

# تعداد آلبوم‌ها در هر اجرا
MAX_POSTS_PER_RUN = max(
    1,
    min(10, int(os.getenv("MAX_POSTS_PER_RUN", "10")))
)

# هر آلبوم دقیقاً ۵ تصویر دارد.
ALBUM_SIZE = 5

# حداکثر تعداد آلبوم از هر دسته
MAX_PER_CATEGORY_PER_RUN = 3

# تعداد عبارت‌های جست‌وجو در هر اجرا
MAX_SEARCH_TERMS_PER_RUN = 12

# تعداد تصاویر قابل دریافت از هر عبارت
MAX_CANDIDATES_PER_QUERY = 20

POST_DELAY_SECONDS = 2
REQUEST_TIMEOUT = 60
DISCOVERY_TIMEOUT = 20

MAX_IMAGE_BYTES = 9_500_000

MIN_IMAGE_WIDTH = 500
MIN_IMAGE_HEIGHT = 350
MIN_IMAGE_AREA = 350_000

MIN_ASPECT_RATIO = 0.35
MAX_ASPECT_RATIO = 3.2

UNKNOWN_CREATORS = {
    "",
    "نامشخص",
    "unknown",
    "anonymous",
    "not known",
    "n/a",
}

ALLOWED_OPENVERSE_LICENSES = {
    "cc0",
    "pdm",
    "by",
    "by-sa",
}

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
    "creative branding",
    "modern editorial design",
    "visual communication design",
    "poster illustration",
    "graphic identity",
    "minimalist logo",
]


# --------------------------------------------------
# HISTORY
# --------------------------------------------------

def load_history():
    try:
        with open(
            HISTORY_FILE,
            "r",
            encoding="utf-8"
        ) as file:
            data = json.load(file)

        if isinstance(data, list):
            return set(data)

        return set()

    except FileNotFoundError:
        return set()

    except json.JSONDecodeError:
        log.warning("History file is damaged. Starting with empty history.")
        return set()


def save_history(history):
    temporary_file = HISTORY_FILE + ".tmp"

    with open(
        temporary_file,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            sorted(history),
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary_file, HISTORY_FILE)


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

    text = re.sub(
        r"(?s)<[^>]*>",
        " ",
        text
    )

    for _ in range(3):
        decoded = html.unescape(text)

        if decoded == text:
            break

        text = decoded

    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def clean_title(value):
    title = clean(value)

    title = re.sub(
        r"\.(jpg|jpeg|png|gif|webp|svg|tif|tiff|bmp)$",
        "",
        title,
        flags=re.IGNORECASE
    )

    title = title.replace("_", " ")
    title = re.sub(r"\s+", " ", title)

    return title.strip(" -_.")


def good_description(value):
    text = clean(value)

    if len(text) < 35 or len(text) > 3000:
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
    ]

    if any(phrase in lower for phrase in bad_phrases):
        return False

    if len(set(text)) < 8:
        return False

    return True


def translate_safely(value):
    text = clean(value)

    if not text:
        return ""

    try:
        translated = clean(translate_text(text))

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
        return False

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
        return 0

    score = min(
        (width * height) / 1_000_000,
        20
    )

    if len(clean(item.get("title"))) > 12:
        score += 3

    if good_description(item.get("description")):
        score += 3

    if clean(item.get("creator")).lower() not in UNKNOWN_CREATORS:
        score += 2

    return score


# --------------------------------------------------
# LICENSE
# --------------------------------------------------

def normalize_openverse_license(item):
    """
    Openverse uses short license codes such as:
    cc0, pdm, by, by-sa.

    Convert them into a format understood by
    the project's license_checker.py.
    """

    code = clean(item.get("license")).lower()
    version = clean(item.get("license_version"))

    if code == "cc0":
        return "CC0"

    if code == "pdm":
        return "PDM"

    if code == "by":
        return "CC BY " + (version or "4.0")

    if code == "by-sa":
        return "CC BY-SA " + (version or "4.0")

    return ""


def check_permission_metadata(item):
    """
    This checks the recorded license metadata.
    It does not independently prove ownership
    or legal permission from the creator.
    """

    if not isinstance(item, dict):
        return False

    creator = clean(item.get("creator"))

    if creator.lower() in UNKNOWN_CREATORS:
        return False

    if not clean(item.get("source_url")):
        return False

    license_value = clean(item.get("license"))

    if not license_value:
        return False

    result = check_image_license(item)

    if not result.get("allowed"):
        # Try the original license URL if the
        # displayed license name was not recognized.
        fallback = dict(item)

        fallback["license"] = clean(
            item.get("license_url")
        )

        result = check_image_license(fallback)

    if not result.get("allowed"):
        return False

    item["license_check"] = result

    return True


# --------------------------------------------------
# OPENVERSE
# --------------------------------------------------

def make_openverse_item(raw, query):
    license_code = clean(
        raw.get("license")
    ).lower()

    if license_code not in ALLOWED_OPENVERSE_LICENSES:
        return None

    width = raw.get("width")
    height = raw.get("height")

    if not image_dimensions_ok(width, height):
        return None

    image_id = clean(raw.get("id"))

    if not image_id:
        return None

    image_url = (
        clean(raw.get("url"))
        or clean(raw.get("thumbnail"))
    )

    if not image_url:
        return None

    title = clean_title(raw.get("title"))

    if not title:
        return None

    creator = clean(raw.get("creator"))

    license_name = normalize_openverse_license(raw)

    if not license_name:
        return None

    item = {
        "id": "openverse:" + image_id,
        "title": title,
        "description": clean(raw.get("description")),
        "creator": creator,
        "license": license_name,
        "license_url": clean(raw.get("license_url")),
        "source_url": clean(
            raw.get("foreign_landing_url")
        ),
        "image_url": image_url,
        "source": "Openverse",
        "query": query,
        "width": width,
        "height": height,
    }

    if not check_permission_metadata(item):
        return None

    return item


def openverse_search_many(query, history):
    params = {
        "q": query,
        "page_size": 50,
        "page": 1,
    }

    response = requests.get(
        OPENVERSE_URL,
        params=params,
        timeout=DISCOVERY_TIMEOUT,
        headers={
            "User-Agent": f"SouthGraphicsBot/{VERSION}"
        },
    )

    response.raise_for_status()

    results = response.json().get("results", [])

    found = []

    for raw in results:
        item = make_openverse_item(raw, query)

        if not item:
            continue

        if item["id"] in history:
            continue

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
            "User-Agent": (
                f"SouthGraphicsBot/{VERSION} "
                "(graphic design discovery)"
            )
        },
    )

    response.raise_for_status()

    pages = response.json().get(
        "query", {}
    ).get("pages", {})

    found = []

    for page in pages.values():
        info_list = page.get("imageinfo") or []

        if not info_list:
            continue

        info = info_list[0]
        metadata = info.get("extmetadata", {})

        width = info.get("width")
        height = info.get("height")

        if not image_dimensions_ok(width, height):
            continue

        page_id = clean(page.get("pageid"))

        if not page_id:
            continue

        image_id = "commons:" + page_id

        if image_id in history:
            continue

        license_name = clean(
            (metadata.get("LicenseShortName") or {}).get("value")
        )

        license_url = clean(
            (metadata.get("LicenseUrl") or {}).get("value")
        )

        creator = clean(
            (metadata.get("Artist") or {}).get("value")
        )

        description = clean(
            (metadata.get("ImageDescription") or {}).get("value")
        )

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

        source_url = (
            "https://commons.wikimedia.org/wiki/"
            + requests.utils.quote(source_title)
        )

        item = {
            "id": image_id,
            "title": title,
            "description": description,
            "creator": creator,
            "license": license_name,
            "license_url": license_url,
            "source_url": source_url,
            "image_url": image_url,
            "source": "Wikimedia Commons",
            "query": query,
            "width": width,
            "height": height,
        }

        if not check_permission_metadata(item):
            continue

        found.append(item)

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

    terms = terms[:MAX_SEARCH_TERMS_PER_RUN]

    for query in terms:
        if len(candidates) >= 300:
            break

        current_history = history | set(candidates)

        # Openverse
        try:
            items = openverse_search_many(
                query,
                current_history
            )

            for item in items:
                candidates.setdefault(
                    item["id"],
                    item
                )

            log.info(
                "Openverse '%s': %d candidates",
                query,
                len(items)
            )

        except Exception as exc:
            log.warning(
                "Openverse error for '%s': %s",
                query,
                exc
            )

        # Wikimedia Commons
        try:
            current_history = history | set(candidates)

            items = commons_search_many(
                query,
                current_history
            )

            for item in items:
                candidates.setdefault(
                    item["id"],
                    item
                )

            log.info(
                "Wikimedia '%s': %d candidates",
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

    pool.sort(
        key=image_quality_score,
        reverse=True
    )

    log.info(
        "Collected %d unique eligible images.",
        len(pool)
    )

    return pool


# --------------------------------------------------
# CATEGORY
# --------------------------------------------------

def get_category(item):
    query = item.get("query") or "graphic design"

    try:
        result = clean(
            categorize(
                query,
                item.get("title", ""),
                item.get("description", "")
            )
        )

        return result or "طراحی گرافیک"

    except Exception as exc:
        log.warning(
            "Categorization failed for '%s': %s",
            item.get("title"),
            exc
        )

        return "طراحی گرافیک"


# --------------------------------------------------
# BUILD FIVE-IMAGE ALBUMS
# --------------------------------------------------

def build_albums(candidates):
    categories = defaultdict(list)

    for item in candidates:
        category = get_category(item)

        item["category"] = category

        categories[category].append(item)

    albums = []

    for category, items in categories.items():
        # Higher-quality images first.
        items.sort(
            key=image_quality_score,
            reverse=True
        )

        # Avoid selecting multiple copies of the same URL.
        unique_items = []
        seen_urls = set()

        for item in items:
            image_url = clean(item.get("image_url"))

            if not image_url or image_url in seen_urls:
                continue

            seen_urls.add(image_url)
            unique_items.append(item)

        # Build albums of exactly five images.
        while len(unique_items) >= ALBUM_SIZE:
            selected = unique_items[:ALBUM_SIZE]
            unique_items = unique_items[ALBUM_SIZE:]

            albums.append({
                "category": category,
                "images": selected,
            })

    random.shuffle(albums)

    log.info(
        "Created %d five-image albums.",
        len(albums)
    )

    return albums


# --------------------------------------------------
# DOWNLOAD IMAGE
# --------------------------------------------------

def download_image(image_url):
    response = requests.get(
        image_url,
        timeout=REQUEST_TIMEOUT,
        stream=True,
        headers={
            "User-Agent": (
                "Mozilla/5.0 "
                "(compatible; SouthGraphicsBot/2.0)"
            )
        },
    )

    try:
        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type",
            ""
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
            if not chunk:
                continue

            content.extend(chunk)

            if len(content) > MAX_IMAGE_BYTES:
                raise ValueError(
                    "Image exceeds upload size limit."
                )

        if not content:
            raise ValueError("Downloaded image is empty.")

        extension = (
            mimetypes.guess_extension(content_type)
            or ".jpg"
        )

        if extension == ".jpe":
            extension = ".jpg"

        return BytesIO(content), extension

    finally:
        response.close()


# --------------------------------------------------
# ALBUM CAPTION
# --------------------------------------------------

def build_album_caption(album):
    images = album["images"]
    category = clean(album["category"])

    first_title = clean_title(
        images[0].get("title")
    )

    translated_title = translate_safely(first_title)

    title = (
        translated_title
        or first_title
        or "مجموعه طراحی گرافیک"
    )

    parts = [
        f"🎨 <b>{html.escape(title)}</b>",
        f"🏷 دسته‌بندی: {html.escape(category)}",
        "",
        "📂 مجموعه‌ای از ۵ اثر منتخب:",
    ]

    for index, item in enumerate(images, start=1):
        creator = clean(item.get("creator"))
        license_name = clean(item.get("license"))
        source_url = clean(item.get("source_url"))

        item_title = clean_title(
            item.get("title")
        )

        if len(item_title) > 45:
            item_title = item_title[:42] + "..."

        line = (
            f"{index}. {html.escape(item_title)}"
            f" — {html.escape(creator)}"
        )

        if source_url:
            line += (
                f' | <a href="{html.escape(source_url, quote=True)}">'
                "منبع</a>"
            )

        if license_name:
            line += (
                f" ({html.escape(license_name)})"
            )

        parts.append(line)

    parts.extend([
        "",
        "#SouthGraphics #طراحی_گرافیک",
    ])

    caption = "\n".join(parts)

    # Telegram album caption limit is 1024 characters.
    if len(caption) > 1024:
        parts = [
            f"🎨 <b>{html.escape(title)}</b>",
            f"🏷 {html.escape(category)}",
            "",
        ]

        for index, item in enumerate(images, start=1):
            creator = clean(item.get("creator"))
            source_url = clean(item.get("source_url"))

            line = (
                f"{index}. {html.escape(creator)}"
            )

            if source_url:
                line += (
                    f' — <a href="{html.escape(source_url, quote=True)}">'
                    "منبع</a>"
                )

            parts.append(line)

        parts.append("#SouthGraphics")

        caption = "\n".join(parts)

    if len(caption) > 1024:
        raise ValueError(
            "Album caption exceeds Telegram's limit."
        )

    return caption


# --------------------------------------------------
# DOWNLOAD COMPLETE ALBUM
# --------------------------------------------------

def download_album_images(album):
    downloaded = []

    try:
        for item in album["images"]:
            image_file, extension = download_image(
                item["image_url"]
            )

            downloaded.append(
                (image_file, extension)
            )

        if len(downloaded) != ALBUM_SIZE:
            raise ValueError(
                "Album does not contain exactly five images."
            )

        return downloaded

    except Exception:
        for image_file, _ in downloaded:
            try:
                image_file.close()
            except Exception:
                pass

        raise


# --------------------------------------------------
# PUBLISH ALBUM
# --------------------------------------------------

def publish_one_album(album):
    images = download_album_images(album)

    caption = build_album_caption(album)

    try:
        result = publish_album(
            images=images,
            caption=caption,
            bot_token=BOT_TOKEN,
            channel_id=CHANNEL_ID,
        )

        if not result.get("success"):
            raise RuntimeError(
                "Album publication was not confirmed."
            )

        if result.get("count") != ALBUM_SIZE:
            raise RuntimeError(
                "Telegram did not confirm all five images."
            )

        return result

    except Exception:
        # publisher.py closes the files after its request.
        # This is an additional safety cleanup.
        for image_file, _ in images:
            try:
                if not image_file.closed:
                    image_file.close()
            except Exception:
                pass

        raise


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

    log.info(
        "South Graphics v%s started.",
        VERSION
    )

    candidates = collect_candidates(history)

    if not candidates:
        log.warning(
            "No eligible images were found."
        )
        return

    albums = build_albums(candidates)

    if not albums:
        log.warning(
            "Not enough images to create a five-image album."
        )
        return

    published = 0
    failed = 0

    category_counts = {}

    for album in albums:
        if published >= MAX_POSTS_PER_RUN:
            break

        category = album["category"]

        if (
            category_counts.get(category, 0)
            >= MAX_PER_CATEGORY_PER_RUN
        ):
            continue

        image_ids = [
            item["id"]
            for item in album["images"]
        ]

        # Prevent previously published images from being reused.
        if any(image_id in history for image_id in image_ids):
            continue

        try:
            result = publish_one_album(album)

            # Save history only after Telegram confirms
            # successful publication of all five images.
            history.update(image_ids)
            save_history(history)

            published += 1

            category_counts[category] = (
                category_counts.get(category, 0) + 1
            )

            log.info(
                "Published album %d/%d | Category: %s | "
                "Images: %d | Message IDs: %s",
                published,
                MAX_POSTS_PER_RUN,
                category,
                result["count"],
                result["message_ids"],
            )

            if published < MAX_POSTS_PER_RUN:
                time.sleep(POST_DELAY_SECONDS)

        except Exception as exc:
            failed += 1

            log.exception(
                "Album publication failed. Category: %s | Error: %s",
                category,
                exc
            )

    log.info(
        "Run completed. Albums published: %d | "
        "Images published: %d | Candidates: %d | "
        "Failures: %d | Categories: %s",
        published,
        published * ALBUM_SIZE,
        len(candidates),
        failed,
        category_counts,
    )

    if published < MAX_POSTS_PER_RUN:
        log.warning(
            "Target was %d albums, but only %d were published.",
            MAX_POSTS_PER_RUN,
            published,
        )


if __name__ == "__main__":
    main()
```
