import logging
import requests

from album_builder import (
    build_media_group,
    close_album_files,
    ALBUM_SIZE,
)

VERSION = "1.0"

REQUEST_TIMEOUT = 120

log = logging.getLogger("south-graphics.publisher")


def publish_album(images, caption, bot_token, channel_id):
    """
    Publish exactly five images as one Telegram album.

    images:
        List of five tuples:
        (BytesIO object, file extension)

    caption:
        HTML caption for the album.

    bot_token:
        Telegram bot token.

    channel_id:
        Telegram channel username or ID.
    """

    bot_token = str(bot_token or "").strip()
    channel_id = str(channel_id or "").strip()

    if not bot_token:
        raise ValueError("BOT_TOKEN is missing.")

    if not channel_id:
        raise ValueError("CHANNEL_ID is missing.")

    if len(images) != ALBUM_SIZE:
        raise ValueError(
            f"Exactly {ALBUM_SIZE} images are required."
        )

    payload, files = build_media_group(
        images,
        caption
    )

    url = (
        f"https://api.telegram.org/"
        f"bot{bot_token}/sendMediaGroup"
    )

    try:
        log.info(
            "Uploading album with %d images to %s.",
            len(images),
            channel_id,
        )

        response = requests.post(
            url,
            data={
                "chat_id": channel_id,
                **payload,
            },
            files=files,
            timeout=REQUEST_TIMEOUT,
        )

        if not response.ok:
            raise RuntimeError(
                f"Telegram HTTP error "
                f"{response.status_code}: "
                f"{response.text[:1000]}"
            )

        try:
            result = response.json()
        except ValueError as exc:
            raise RuntimeError(
                "Telegram returned invalid JSON."
            ) from exc

        if not result.get("ok"):
            raise RuntimeError(
                "Telegram API rejected album: "
                + str(result)
            )

        messages = result.get("result", [])

        if len(messages) != ALBUM_SIZE:
            raise RuntimeError(
                "Telegram did not confirm all five images. "
                f"Confirmed: {len(messages)}"
            )

        message_ids = [
            message.get("message_id")
            for message in messages
        ]

        log.info(
            "Album published successfully. Message IDs: %s",
            message_ids,
        )

        return {
            "success": True,
            "message_ids": message_ids,
            "count": len(messages),
            "chat": channel_id,
        }

    finally:
        close_album_files(files)
