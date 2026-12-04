import logging
from collections import defaultdict

log = logging.getLogger("south-graphics.project-matcher")

ALBUM_SIZE = 5


def clean_text(value):
    return str(value or "").strip()


def valid_project_image(item):
    """Check whether an image has the required project metadata."""

    if not isinstance(item, dict):
        return False

    required_fields = [
        "id",
        "project_id",
        "project_url",
        "image_url",
        "license",
    ]

    if not all(clean_text(item.get(field)) for field in required_fields):
        return False

    # Do not assume that a publicly visible image can be republished.
    if item.get("redistribution_allowed") is not True:
        return False

    return True


def group_project_images(images):
    """
    Group images only when they have an explicit shared project ID.

    Each image must contain:
        id
        project_id
        project_url
        image_url
        license
        redistribution_allowed = True
    """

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
    """Return projects containing exactly five eligible images."""

    grouped = group_project_images(images)
    albums = []

    for (source, project_id), project_images in grouped.items():

        # Remove duplicate image IDs.
        unique_images = {}
        for image in project_images:
            unique_images.setdefault(
                clean_text(image.get("id")),
                image
            )

        project_images = list(unique_images.values())

        if len(project_images) < ALBUM_SIZE:
            continue

        project_images.sort(
            key=lambda item: (
                -int(item.get("width") or 0)
                * int(item.get("height") or 0)
            )
        )

        selected_images = project_images[:ALBUM_SIZE]

        # Every selected image must point to the same project URL.
        project_urls = {
            clean_text(image.get("project_url"))
            for image in selected_images
        }

        if len(project_urls) != 1:
            log.warning(
                "Project %s has inconsistent project URLs.",
                project_id
            )
            continue

        project_title = (
            clean_text(selected_images[0].get("project_title"))
            or clean_text(selected_images[0].get("title"))
            or "Untitled project"
        )

        albums.append({
            "project_id": project_id,
            "project_title": project_title,
            "project_url": project_urls.pop(),
            "source": source,
            "creator": (
                clean_text(selected_images[0].get("creator"))
                or "Unknown"
            ),
            "images": selected_images,
            "image_count": ALBUM_SIZE,
        })

    log.info(
        "Found %d complete five-image projects.",
        len(albums)
    )

    return albums
