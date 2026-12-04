import json
import logging
import mimetypes
import re
from io import BytesIO

log = logging.getLogger("south-graphics.album")

ALBUM_SIZE = 5
MAX_TELEGRAM_ALBUM_SIZE = 10


def normalize_extension(extension):
    """Normalize image file extension."""

    extension = str(extension or ".jpg").lower().strip()

    if not extension.startswith("."):
        extension = "." + extension

    if not re.fullmatch(r"\.[a-z0-9]{2,5}", extension):
        return ".jpg"

    return extension


def validate_images(images):
    """Validate that an album contains exactly five images."""

    if not isinstance(images, (list, tuple)):
        raise ValueError("Images must be a list.")

    if len(images) != ALBUM_SIZE:
        raise ValueError(
            f"An album must contain exactly {ALBUM_SIZE} images. "
            f"Received: {len(images)}"
        )

    for index, image in enumerate(images):
        if not isinstance(image, (list, tuple)) or len(image) != 2:
            raise ValueError(
                f"Invalid image structure at position {index + 1}."
            )

        image_file, extension = image

        if not isinstance(image_file, BytesIO):
            raise ValueError(
                f"Image {index + 1} must be a BytesIO object."
            )

        image_file.seek(0)

        if not image_file.read(1):
            raise ValueError(
                f"Image {index + 1} is empty."
            )

        image_file.seek(0)

        if not extension:
            raise ValueError(
                f"Image {index + 1} has no extension."
            )

    return True


def build_media_group(images, caption):
    """
    Build Telegram sendMediaGroup payload.

    images:
        List of five tuples:
        (BytesIO object, file extension)

    caption:
        HTML caption for the first image.
    """

    validate_images(images)

    if not isinstance(caption, str):
        raise ValueError("Caption must be a string.")

    if not caption.strip():
        raise ValueError("Album caption cannot be empty.")

    media = []
    files = {}

    for index, (image_file, extension) in enumerate(images):
        extension = normalize_extension(extension)

        attachment_name = f"image{index}"

        mime_type = mimetypes.guess_type(
            "image" + extension
        )[0] or "image/jpeg"

        image_file.seek(0)

        media_item = {
            "type": "photo",
            "media": f"attach://{attachment_name}",
        }

        # Telegram allows a caption on the first media item.
        if index == 0:
            media_item["caption"] = caption[:1024]
            media_item["parse_mode"] = "HTML"

        media.append(media_item)

        files[attachment_name] = (
            f"south_graphics_{index + 1}{extension}",
            image_file,
            mime_type,
        )

    if not (
        ALBUM_SIZE <= len(media)
        <= MAX_TELEGRAM_ALBUM_SIZE
    ):
        raise ValueError("Invalid Telegram media group size.")

    payload = {
        "media": json.dumps(
            media,
            ensure_ascii=False
        )
    }

    log.info(
        "Prepared Telegram album with %d images.",
        len(media)
    )

    return payload, files


def close_album_files(files):
    """Close all image streams after upload."""

    for file_data in files.values():
        try:
            image_file = file_data[1]

            if hasattr(image_file, "close"):
                image_file.close()

        except Exception:
            log.exception("Could not close album image.")
