import logging
import re

log = logging.getLogger("south-graphics.license-checker")

ALLOWED_LICENSES = {
    "cc0",
    "pdm",
    "cc-by",
    "cc-by-sa",
}

FORBIDDEN_TERMS = (
    "noncommercial",
    "non-commercial",
    "by-nc",
    "by-nd",
    "no derivatives",
    "no-derivatives",
    "all rights reserved",
)


def normalize_license(value):
    """Normalize license metadata."""

    value = str(value or "").strip().lower()

    value = value.replace("_", "-")
    value = re.sub(r"\s+", "-", value)

    return value


def identify_license(value):
    """Identify supported Creative Commons licenses."""

    license_value = normalize_license(value)

    if not license_value:
        return None

    if any(term in license_value for term in FORBIDDEN_TERMS):
        return None

    if "cc0" in license_value:
        return "cc0"

    if (
        "public-domain" in license_value
        or "publicdomain" in license_value
        or "pdm" in license_value
    ):
        return "pdm"

    if re.search(
        r"creativecommons\.org/licenses/by-sa/",
        license_value
    ):
        return "cc-by-sa"

    if re.search(
        r"creativecommons\.org/licenses/by/",
        license_value
    ):
        return "cc-by"

    if re.fullmatch(
        r"cc-by-sa(?:-[0-9.]+)?",
        license_value
    ):
        return "cc-by-sa"

    if re.fullmatch(
        r"cc-by(?:-[0-9.]+)?",
        license_value
    ):
        return "cc-by"

    if license_value in ALLOWED_LICENSES:
        return license_value

    return None


def check_image_license(item):
    """
    Check whether an image has a supported redistribution license.

    A public image or a source URL alone does not establish permission.
    """

    if not isinstance(item, dict):
        return {
            "allowed": False,
            "reason": "Invalid image metadata.",
        }

    license_value = (
        item.get("license")
        or item.get("license_url")
        or ""
    )

    identified = identify_license(license_value)

    if not identified:
        return {
            "allowed": False,
            "reason": "Unsupported or unknown license.",
        }

    if not item.get("source_url"):
        return {
            "allowed": False,
            "reason": "Original source URL is missing.",
        }

    if not item.get("creator"):
        return {
            "allowed": False,
            "reason": "Creator attribution is missing.",
        }

    if identified in {"cc-by", "cc-by-sa"}:
        attribution_required = True
    else:
        attribution_required = False

    return {
        "allowed": True,
        "license": identified,
        "attribution_required": attribution_required,
        "reason": "Supported license identified.",
    }


def check_project_license(images):
    """Allow a project only if all five images pass the license check."""

    if not isinstance(images, list) or len(images) != 5:
        return {
            "allowed": False,
            "reason": "A project must contain exactly five images.",
        }

    results = []

    for index, image in enumerate(images):
        result = check_image_license(image)

        if not result["allowed"]:
            log.warning(
                "Image %d rejected: %s",
                index + 1,
                result["reason"],
            )

            return {
                "allowed": False,
                "reason": (
                    f"Image {index + 1}: "
                    f"{result['reason']}"
                ),
            }

        results.append(result)

    return {
        "allowed": True,
        "images": results,
        "reason": "All five images passed license checks.",
    }
