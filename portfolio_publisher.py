import os
import re
import json
import html
import logging
from html.parser import HTMLParser
from urllib.parse import urlparse
import requests

from translator import translate_text
from categorizer import categorize

log = logging.getLogger("south-graphics.portfolio")

LINKS_FILE = "portfolio_links.json"
HISTORY_FILE = "portfolio_published.json"
ALLOWED_DOMAINS = {"behance.net", "www.behance.net", "dribbble.com", "www.dribbble.com"}

class MetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.title_parts = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            value = attrs.get("content", "")
            if key and value:
                self.meta[key] = value
        elif tag.lower() == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title and data.strip():
            self.title_parts.append(data.strip())

def clean(value):
    return " ".join(html.unescape(str(value or "")).split()).strip()

def valid_portfolio_url(url):
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            host in ALLOWED_DOMAINS or
            any(host.endswith("." + domain) for domain in ("behance.net", "dribbble.com"))
        )
    except Exception:
        return False

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def fetch_page_metadata(url):
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; SouthGraphicsBot/1.3; +https://github.com/)"
    }
    response = requests.get(url, headers=headers, timeout=20, allow_redirects=True)
    response.raise_for_status()
    parser = MetaParser()
    parser.feed(response.text[:1_000_000])
    meta = parser.meta
    title = meta.get("og:title") or meta.get("twitter:title") or "نمونه‌کار طراحی"
    description = (
        meta.get("og:description") or meta.get("description") or
        meta.get("twitter:description") or ""
    )
    creator = (
        meta.get("author") or meta.get("article:author") or
        meta.get("og:site_name") or ""
    )
    return clean(title), clean(description), clean(creator)

def make_portfolio_post(entry):
    url = clean(entry.get("url"))
    if not valid_portfolio_url(url):
        raise ValueError("URL must be a valid HTTPS Behance or Dribbble project/profile link.")

    title = clean(entry.get("title"))
    description = clean(entry.get("description"))
    creator = clean(entry.get("creator"))
    category_hint = clean(entry.get("category"))

    # User-provided fields take priority; page metadata fills missing fields.
    if not title or not description or not creator:
        try:
            page_title, page_description, page_creator = fetch_page_metadata(url)
            title = title or page_title
            description = description or page_description
            creator = creator or page_creator
        except Exception as exc:
            log.warning("Could not read page metadata for %s: %s", url, exc)

    title = title or "نمونه‌کار طراحی"
    description = description or "برای مشاهده جزئیات این نمونه‌کار، صفحه اصلی آن را ببینید."
    creator = creator or "در صفحه اصلی اثر"
    category = categorize(category_hint, title, description)

    title_fa = translate_text(title)
    description_fa = translate_text(description)
    category_fa = category_hint if category_hint else category

    def esc(value):
        return html.escape(str(value or ""), quote=True)

    parts = [
        "🧑‍🎨 <b>معرفی نمونه‌کار طراح</b>",
        f"\n🎨 <b>{esc(title_fa or title)}</b>",
    ]
    if title_fa and title_fa.lower() != title.lower():
        parts.append(f"🔎 <b>عنوان اصلی:</b> {esc(title)}")
    parts.extend([
        f"\n👤 <b>طراح:</b> {esc(creator)}",
        f"🏷 <b>دسته‌بندی:</b> {esc(category_fa)}",
        f"\n📝 <b>معرفی اثر:</b>\n{esc(description_fa or description)[:700]}",
        f"\n🌐 <b>پلتفرم:</b> {esc(urlparse(url).hostname)}",
        f"🔗 <a href=\"{esc(url)}\">مشاهده نمونه‌کار اصلی</a>",
        "\n\n✨ بررسی کن، ایده بگیر و از خالق اثر حمایت کن.",
        "\n#SouthGraphics #معرفی_طراح #نمونه_کار",
    ])
    return "\n".join(parts)[:4000]

def publish_portfolio(bot_token, channel_id):
    entries = load_json(LINKS_FILE, [])
    history = set(load_json(HISTORY_FILE, []))
    if not isinstance(entries, list):
        log.error("%s must contain a JSON list.", LINKS_FILE)
        return False

    for entry in entries:
        if not isinstance(entry, dict) or entry.get("enabled") is not True:
            continue
        url = clean(entry.get("url"))
        if not url or url in history:
            continue
        try:
            caption = make_portfolio_post(entry)
            response = requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                data={
                    "chat_id": channel_id,
                    "text": caption,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": "true",
                },
                timeout=30,
            )
            if not response.ok:
                raise RuntimeError(f"Telegram error {response.status_code}: {response.text[:400]}")
            history.add(url)
            save_json(HISTORY_FILE, sorted(history))
            log.info("Published portfolio link: %s", url)
            return True
        except Exception as exc:
            log.exception("Portfolio post failed for %s: %s", url, exc)
            # Keep this entry for retry and continue to the next one.
    return False
