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
                "Commons error for '%s': %
