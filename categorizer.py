import re

CATEGORIES = [
    ("طراحی پوستر", ["poster", "poster design", "flyer", "event graphic"]),
    ("طراحی لوگو و هویت بصری", ["logo", "branding", "brand identity", "visual identity"]),
    ("تایپوگرافی", ["typography", "type design", "lettering", "font"]),
    ("طراحی بسته‌بندی", ["packaging", "package design", "label design"]),
    ("طراحی سه‌بعدی", ["3d", "three dimensional", "cgi", "render", "3d design"]),
    ("طراحی رابط کاربری", ["ui", "ux", "interface", "app design", "web design"]),
    ("تصویرسازی", ["illustration", "illustrator", "character design"]),
    ("طراحی گرافیک و editorial", ["editorial", "graphic design", "layout", "print design"]),
]

def categorize(*values):
    text = " ".join(str(v or "") for v in values).lower()
    text = re.sub(r"[^a-z0-9آ-ی\s-]", " ", text)
    for category, keywords in CATEGORIES:
        if any(keyword in text for keyword in keywords):
            return category
    return "طراحی گرافیک"
