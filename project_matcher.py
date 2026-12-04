import logging
from collections import defaultdict

from license_checker import check_image_license

VERSION = "1.1"
ALBUM_SIZE = 5

log = logging.getLogger("south-graphics.project-matcher")


def clean_text(value):
    return str(value or "").strip()


def valid_project_image(item):
    """Validate project metadata and redistribution permission."""

    if not isinstance(item, dict):
        return False

    required_fields = [
        "id",
        "project_id",
        "project_url",
        "image_url",
        "license",
        "source",
        "creator",
    ]

    for field in required_fields:
        if not clean_text(item.get(field)):
            return False

    license_result = check_image_license(item)

    if not license_result.get("allowed"):
        return False

    # Permission is derived from the license checker,
    # not trusted from unverified source metadata.
    item["redistribution_allowed"] = True
    item["license_check"] = license_result

    return True


def group_project_images(images):
    """Group eligible images by source and explicit project ID."""

    projects = defaultdict(list)

    for item in images:
        if not valid_project_image(item):
            continue

        project_key = (
            clean_text(item.get("source")).lower(),
            clean_text(item.get("project_id")),
        )

        projects[project_key].append(item)

    return projects


def build_project_albums(images):
    """Build albums containing exactly five eligible project images."""

    grouped = group_project_images(images)
    albums = []

    for (source, project_id), project_images in grouped.items():

        unique_images = {}

        for image in project_images:
            image_id = clean_text(image.get("id"))

            if image_id:
                unique_images.setdefault(image_id, image)

        project_images = list(unique_images.values())

        if len(project_images) < ALBUM_SIZE:
            continue

        project_urls = {
            clean_text(image.get("project_url"))
            for image in project_images
        }

        if len(project_urls) != 1:
            log.warning(
                "Project %s rejected: inconsistent project URLs.",
                project_id,
            )
            continue

        # Prefer larger images.
        def resolution(image):
            try:
                width = int(image.get("width") or 0)
                height = int(image.get("height") or 0)
                return width * height
            except (TypeError, ValueError):
                return 0

        project_images.sort(
            key=resolution,
            reverse=True,
        )

        selected_images = project_images[:ALBUM_SIZE]

        # Recheck the selected five images.
        if not all(
            valid_project_image(image)
            for image in selected_images
        ):
            continue

        project_title = (
            clean_text(selected_images[0].get("project_title"))
            or clean_text(selected_images[0].get("title"))
            or "Untitled project"
        )

        creator = clean_text(
            selected_images[0].get("creator")
        ) or "Unknown"

        albums.append({
            "project_id": project_id,
            "project_title": project_title,
            "project_url": next(iter(project_urls)),
            "source": source,
            "creator": creator,
            "images": selected_images,
            "image_count": ALBUM_SIZE,
        })

    log.info(
        "Found %d eligible five-image projects.",
        len(albums),
    )

    return albums
