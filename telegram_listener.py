import logging

from telethon import TelegramClient, events
from telethon.errors import SessionPasswordNeededError
from telethon.tl.types import User

from config import settings
from ai_agent import parse_broker_message
from database import save_or_update_listing

logger = logging.getLogger(__name__)


def _extract_phone_fallback(event) -> str | None:
    try:
        sender = event.sender
        if isinstance(sender, User) and sender.phone:
            return sender.phone
    except Exception:
        pass
    return None


client = TelegramClient(
    "session_name",
    settings.telegram_api_id,
    settings.telegram_api_hash,
)


def _parse_groups(raw: str):
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


target_groups = _parse_groups(settings.telegram_target_groups)


@client.on(events.NewMessage(chats=target_groups))
async def on_new_message(event):
    text = event.raw_text or ""
    sender_id = str(event.sender_id) if event.sender_id else "unknown"
    logger.info("Received message from sender %s (%d chars)", sender_id, len(text))

    if len(text.strip()) < 15:
        logger.info("Ignoring message: too short")
        return

    parsed = await parse_broker_message(text)
    if not parsed or not parsed.is_valid_listing:
        logger.info("Ignoring non-listing message from sender %s", sender_id)
        return

    if not parsed.contact_phone:
        parsed.contact_phone = _extract_phone_fallback(event)

    await save_or_update_listing(data=parsed, raw_text=text, sender_id=sender_id)
    logger.info(">>> NEW LISTING: %s | %s | %s | %s", parsed.listing_type or "N/A", parsed.configuration or "N/A", parsed.city or "N/A", parsed.contact_phone or "no phone")


async def start_listener():
    await client.start(phone=settings.telegram_phone_number)
    logger.info("Telegram listener started. Listening for messages...")
    await client.run_until_disconnected()


async def stop_listener():
    await client.disconnect()
    logger.info("Telegram listener stopped.")
