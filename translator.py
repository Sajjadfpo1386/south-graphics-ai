import logging
import re
import time
import requests

log = logging.getLogger("south-graphics.translator")
GOOGLE_URL = "https://translate.googleapis.com/translate_a/single"
MYMEMORY_URL = "https://api.mymemory.translated.net/get"

def _clean_translation(text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text

def translate_google(text):
    response = requests.get(
        GOOGLE_URL,
        params={"client": "gtx", "sl": "auto", "tl": "fa", "dt": "t", "q": text},
        timeout=20,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    response.raise_for_status()
    payload = response.json()
    translated = "".join(part[0] for part in payload[0] if part and part[0])
    return _clean_translation(translated)

def translate_mymemory(text):
    response = requests.get(
        MYMEMORY_URL,
        params={"q": text[:450], "langpair": "en|fa"},
        timeout=20,
        headers={"User-Agent": "SouthGraphicsBot/1.2"},
    )
    response.raise_for_status()
    data = response.json()
    if data.get("responseStatus") not in (200, "200"):
        raise RuntimeError(data.get("responseDetails", "MyMemory translation failed"))
    return _clean_translation(data.get("responseData", {}).get("translatedText", ""))

def translate_text(text):
    text = _clean_translation(text)
    if not text:
        return ""
    # Avoid sending very long descriptions to free translation endpoints.
    text = text[:1200]
    for translator in (translate_google, translate_mymemory):
        try:
            result = translator(text)
            if result:
                return result
        except Exception as exc:
            log.warning("%s failed: %s", translator.__name__, exc)
            time.sleep(1)
    # If both services are temporarily unavailable, preserve the source text.
    return text
