
import os
import re
import json
import time
import html
import random
import logging
import mimetypes
from io import BytesIO
from collections import defaultdict
from urllib.parse import quote

import requests

from translator import translate_text
from categorizer import categorize
from publisher import publish_album
from license_checker import check_image_license


VERSION = "2.3"

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@SouthGraphicsnews").strip()

TEST_MODE = os.getenv(
    "TEST_MODE", "true"
).strip().lower() in {"true", "1", "yes", "on"}

HISTORY_FILE = "published.json"

COMMONS_URL = "https://commons.wikimedia.org/w/api.php"

ALBUM_SIZE = 5

MAX_POSTS_PER_RUN = max(
    1, min(10, int(os.getenv("MAX_POSTS_PER_RUN", "10")))
)

# تعداد جست‌وجو در هر اجرا محدود شده تا فشار به Wikimedia کم شود.
MAX_SEARCH_TERMS_PER_RUN = 2

MAX_CANDIDATES_PER_QUERY = 30
MAX_IMAGE_BYTES = 9_500_000

REQUEST_TIMEOUT = 45
POST_DELAY_SECONDS = 3
SEARCH_DELAY_SECONDS = 10

MIN_IMAGE_WIDTH = 500
MIN_IMAGE_HEIGHT = 350
MIN_IMAGE_AREA = 350_000

MAX_PER_CATEGORY_PER_RUN = 3

RATE_LIMITED = False

SEARCH_TERMS = [
    "graphic design poster",
    "logo design",
    "typography poster",
    "packaging design",
    "editorial illustration",
    "brand identity",
    "minimal poster",
    "book cover design",
    "graphic illustration",
    "3D typography",
    "album cover design",
    "infographic design",
    "print design",
    "geometric design",
    "visual communication",
    "Swiss style poster",
    "experimental typography",
    "creative branding",
    "modern editorial design",
    "poster illustration",
    "minimalist logo",
    "graphic art",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("south-graphics")

session = requests.Session()

session.headers.update({
    "User-Agent": (
        "SouthGraphicsPublisher/2.3 "
        "(educational graphic design image publisher; "
        "contact: south-graphics GitHub repository)"
    ),
    "Accept": "application/json",
})

# ==================================================
# TEXT HELPERS
# ==================================================

def clean(value):
    text = str(value or "")

    text = re.sub(
        r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>",
        " ",
        text
    )

    text = re.sub(r"(?s)<[^>]*>", " ", text)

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

    return re.sub(r"\s+", " ", title).strip(" -_.")


def translate_safely(value):
    value = clean(value)

    if not value:
        return ""

    try:
        return clean(translate_text(value))

    except Exception as exc:
        log.warning("Translation failed: %s", exc)
        return ""


# ==================================================
# HISTORY
# ==================================================

def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        if isinstance(data, list):
            return set(data)

        return set()

    except FileNotFoundError:
        return set()

    except Exception as exc:
        log.warning("Could not read history: %s", exc)
        return set()


def save_history(history):
    temporary_file = HISTORY_FILE + ".tmp"

    with open(temporary_file, "w", encoding="utf-8") as file:
        json.dump(
            sorted(history),
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary_file, HISTORY_FILE)


# ==================================================
# IMAGE QUALITY
# ==================================================

def image_dimensions_ok(width, height):
    try:
        width = int(width)
        height = int(height)

    except (TypeError, ValueError):
        return False

    if width < MIN_IMAGE_WIDTH:
        return False

    if height < MIN_IMAGE_HEIGHT:
        return False

    if width * height < MIN_IMAGE_AREA:
        return False

    ratio = width / height

    return 0.35 <= ratio <= 3.2


def image_quality_score(item):
    try:
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)

    except (TypeError, ValueError):
        return 0

    score = min((width * height) / 1_000_000, 20)

    if len(clean(item.get("title"))) > 12:
        score += 3

    if len(clean(item.get("description"))) > 35:
        score += 2

    if clean(item.get("creator")):
        score += 2

    return score


# ==================================================
# LICENSE CHECK
# ==================================================

def check_permission_metadata(item):
    if not isinstance(item, dict):
        return False

    if not clean(item.get("creator")):
        return False

    if not clean(item.get("source_url")):
        return False

    if not clean(item.get("license")):
        return False

    result = check_image_license(item)

    if not result.get("allowed"):
        fallback = dict(item)
        fallback["license"] = item.get("license_url", "")

        result = check_image_license(fallback)

    if not result.get("allowed"):
        return False

    item["license_check"] = result

    return True


# ==================================================
# WIKIMEDIA COMMONS REQUEST
# ==================================================

def commons_request(params):
    global RATE_LIMITED

    if RATE_LIMITED:
        return {}

    try:
        response = session.get(
            COMMONS_URL,
            params=params,
            timeout=REQUEST_TIMEOUT
        )

        if response.status_code == 429:
            RATE_LIMITED = True

            retry_after = response.headers.get("Retry-After")

            log.warning(
                "Wikimedia rate limit reached. "
                "Retry-After: %s. Stopping searches for this run.",
                retry_after or "not provided"
            )

            return {}

        response.raise_for_status()

        data = response.json()

        if "error" in data:
            log.warning(
                "Wikimedia API returned an error: %s",
                data["error"]
            )
            return {}

        return data

    except requests.RequestException as exc:
        log.warning("Wikimedia request failed: %s", exc)
        return {}

    except ValueError as exc:
        log.warning("Invalid Wikimedia response: %s", exc)
        return {}


# ==================================================
# COMMONS SEARCH
# ==================================================

def commons_search(query, history):
    if RATE_LIMITED:
        return []

    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": "filetype:bitmap " + query,
        "gsrnamespace": 6,
        "gsrlimit": 50,
        "prop": "imageinfo",
        "iiprop": "url|size|extmetadata",
        "iiurlwidth": 1600,
    }

    data = commons_request(params)

    pages = (
        data.get("query", {}).get("pages", {})
        if data else {}
    )

    found = []

    rejected = defaultdict(int)

    for page in pages.values():
        info_list = page.get("imageinfo") or []

        if not info_list:
            rejected["missing_image_info"] += 1
            continue

        info = info_list[0]
        metadata = info.get("extmetadata", {})

        width = info.get("width")
        height = info.get("height")

        if not image_dimensions_ok(width, height):
            rejected["low_image_quality"] += 1
            continue

        page_id = str(page.get("pageid") or "").strip()

        if not page_id:
            rejected["missing_id"] += 1
            continue

        image_id = "commons:" + page_id

        if image_id in history:
            rejected["already_published"] += 1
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

        title = clean_title(
            page.get("title", "").replace("File:", "")
        )

        if not image_url or not title:
            rejected["missing_image_or_title"] += 1
            continue

        source_title = page.get("title", "").replace(" ", "_")

        source_url = (
            "https://commons.wikimedia.org/wiki/"
            + quote(source_title, safe=":_")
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
            rejected["license_or_attribution"] += 1
            continue

        found.append(item)

        if len(found) >= MAX_CANDIDATES_PER_QUERY:
            break

    log.info(
        "Commons '%s': %d candidates | rejected: %s",
        query,
        len(found),
        dict(rejected)
    )

    return found


# ==================================================
# COLLECT
# ==================================================

def collect_candidates(history):
    candidates = {}

    terms = SEARCH_TERMS[:]
    random.shuffle(terms)

    terms = terms[:MAX_SEARCH_TERMS_PER_RUN]

    for index, query in enumerate(terms):
        if RATE_LIMITED:
            break

        current_history = history | set(candidates.keys())

        items = commons_search(query, current_history)

        for item in items:
            candidates.setdefault(item["id"], item)

        if index < len(terms) - 1 and not RATE_LIMITED:
            time.sleep(SEARCH_DELAY_SECONDS)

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


# ==================================================
# CATEGORIES AND ALBUMS
# ==================================================

def get_category(item):
    try:
        result = categorize(
            item.get("query", ""),
            item.get("title", ""),
            item.get("description", "")
        )

        return clean(result) or "طراحی گرافیک"

    except Exception as exc:
        log.warning("Categorization failed: %s", exc)
        return "طراحی گرافیک"


def build_albums(candidates):
    categories = defaultdict(list)

    for item in candidates:
        category = get_category(item)
        item["category"] = category

        categories[category].append(item)

    albums = []

    for category, items in categories.items():
        items.sort(
            key=image_quality_score,
            reverse=True
        )

        unique_items = []
        seen_urls = set()

        for item in items:
            image_url = clean(item.get("image_url"))

            if not image_url or image_url in seen_urls:
                continue

            seen_urls.add(image_url)
            unique_items.append(item)

        while len(unique_items) >= ALBUM_SIZE:
            selected = unique_items[:ALBUM_SIZE]
            unique_items = unique_items[ALBUM_SIZE:]

            albums.append({
                "category": category,
                "images": selected,
            })

    random.shuffle(albums)

    log.info(
        "Created %d albums with exactly five images.",
        len(albums)
    )

    return albums


# ==================================================
# DOWNLOAD IMAGES
# ==================================================

def download_image(image_url):
    response = session.get(
        image_url,
        timeout=REQUEST_TIMEOUT,
        stream=True
    )

    try:
        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type", ""
        ).split(";")[0].lower()

        if not content_type.startswith("image/"):
            raise ValueError(
                "URL did not return an image: " + content_type
            )

        content = bytearray()

        for chunk in response.iter_content(64 * 1024):
            if chunk:
                content.extend(chunk)

            if len(content) > MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds size limit.")

        if not content:
            raise ValueError("Downloaded image is empty.")

        extension = mimetypes.guess_extension(
            content_type
        ) or ".jpg"

        if extension == ".jpe":
            extension = ".jpg"

        return BytesIO(content), extension

    finally:
        response.close()


def download_album_images(album):
    downloaded = []

    try:
        for item in album["images"]:
            image_file, extension = download_image(
                item["image_url"]
            )

            downloaded.append((image_file, extension))

        if len(downloaded) != ALBUM_SIZE:
            raise ValueError(
                "Album must contain exactly five images."
            )

        return downloaded

    except Exception:
        for image_file, _ in downloaded:
            image_file.close()

        raise


# ==================================================
# CAPTION
# ==================================================

def build_album_caption(album):
    images = album["images"]

    first_title = clean_title(
        images[0].get("title")
    )

    translated_title = translate_safely(first_title)

    title = (
        translated_title
        or first_title
        or "مجموعه طراحی گرافیک"
    )

    category = clean(album["category"])

    parts = [
        f"🎨 <b>{html.escape(title)}</b>",
        f"🏷 دسته‌بندی: {html.escape(category)}",
        "",
        "📂 مجموعه‌ای از ۵ اثر منتخب:",
    ]

    for index, item in enumerate(images, start=1):
        creator = clean(item.get("creator"))
        item_title = clean_title(item.get("title"))
        source_url = clean(item.get("source_url"))

        if len(item_title) > 40:
            item_title = item_title[:37] + "..."

        line = (
            f"{index}. {html.escape(item_title)}"
            f" — {html.escape(creator)}"
        )

        if source_url:
            line += (
                f' | <a href="{html.escape(source_url, quote=True)}">'
                "منبع</a>"
            )

        parts.append(line)

    parts.extend([
        "",
        "#SouthGraphics #طراحی_گرافیک",
    ])

    caption = "\n".join(parts)

    if len(caption) > 1024:
        parts = [
            f"🎨 <b>{html.escape(title)}</b>",
            f"🏷 {html.escape(category)}",
            "",
        ]

        for index, item in enumerate(images, start=1):
            creator = clean(item.get("creator"))
            source_url = clean(item.get("source_url"))

            line = f"{index}. {html.escape(creator)}"

            if source_url:
                line += (
                    f' — <a href="{html.escape(source_url, quote=True)}">'
                    "منبع</a>"
                )

            parts.append(line)

        caption = "\n".join(parts)

    if len(caption) > 1024:
        raise ValueError("Caption exceeds Telegram's limit.")

    return caption


# ==================================================
# TEST MODE
# ==================================================

def test_album(album):
    images = download_album_images(album)

    try:
        total_bytes = sum(
            len(image_file.getvalue())
            for image_file, _ in images
        )

        caption = build_album_caption(album)

        log.info(
            "TEST OK | Category: %s | Images: %d | "
            "Total bytes: %d | Caption chars: %d",
            album["category"],
            len(images),
            total_bytes,
            len(caption)
        )

        for index, item in enumerate(
            album["images"],
            start=1
        ):
            log.info(
                "TEST IMAGE %d | %s | %s | %s",
                index,
                item.get("title"),
                item.get("source"),
                item.get("license")
            )

        return True

    finally:
        for image_file, _ in images:
            image_file.close()


# ==================================================
# PUBLISH
# ==================================================

def publish_one_album(album):
    images = download_album_images(album)

    try:
        caption = build_album_caption(album)

        result = publish_album(
            images=images,
            caption=caption,
            bot_token=BOT_TOKEN,
            channel_id=CHANNEL_ID
        )

        if not isinstance(result, dict):
            raise RuntimeError(
                "Publisher returned an invalid response."
            )

        if not result.get("success"):
            raise RuntimeError(
                "Telegram did not confirm publication."
            )

        if result.get("count") != ALBUM_SIZE:
            raise RuntimeError(
                "Telegram did not confirm all five images."
            )

        return result

    finally:
        for image_file, _ in images:
            try:
                if not image_file.closed:
                    image_file.close()
            except Exception:
                pass


# ==================================================
# MAIN
# ==================================================

def main():
    log.info("South Graphics v%s started.", VERSION)
    log.info("TEST_MODE = %s", TEST_MODE)

    if not TEST_MODE:
        if not BOT_TOKEN:
            raise RuntimeError("BOT_TOKEN secret is missing.")

        if not CHANNEL_ID:
            raise RuntimeError("CHANNEL_ID is missing.")

    history = load_history()

    candidates = collect_candidates(history)

    if RATE_LIMITED:
        log.warning(
            "Wikimedia rate limit detected. "
            "This run stopped safely."
        )

    if not candidates:
        log.warning("No eligible images were found.")
        return

    albums = build_albums(candidates)

    if not albums:
        log.warning(
            "Not enough images to create five-image albums."
        )
        return

    tested = 0
    published = 0
    failed = 0

    category_counts = {}

    for album in albums:
        if TEST_MODE:
            if tested >= MAX_POSTS_PER_RUN:
                break
        else:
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

        if any(image_id in history for image_id in image_ids):
            continue

        try:
            if TEST_MODE:
                test_album(album)
                tested += 1

            else:
                result = publish_one_album(album)

                history.update(image_ids)
                save_history(history)

                published += 1

                log.info(
                    "PUBLISHED ALBUM %d | Category: %s | "
                    "Messages: %s",
                    published,
                    category,
                    result.get("message_ids")
                )

            category_counts[category] = (
                category_counts.get(category, 0) + 1
            )

            time.sleep(POST_DELAY_SECONDS)

        except Exception as exc:
            failed += 1

            log.exception(
                "Album processing failed: %s",
                exc
            )

    if TEST_MODE:
        log.info(
            "TEST COMPLETE | Valid albums: %d | "
            "Candidates: %d | Failures: %d",
            tested,
            len(candidates),
            failed
        )

        log.info(
            "TEST MODE: Nothing was published to Telegram."
        )

    else:
        log.info(
            "PUBLISH COMPLETE | Albums: %d | Images: %d | "
            "Candidates: %d | Failures: %d",
            published,
            published * ALBUM_SIZE,
            len(candidates),
            failed
        )


if __name__ == "__main__":
    main()
