import asyncio
import csv
import json
import logging
import time
import re
from datetime import datetime
from pathlib import Path

from concurrent.futures import ThreadPoolExecutor

import requests
from config import settings
from database import AsyncSessionLocal, init_db, save_or_update_listing
from schemas import ListingExtraction, PropertyListingDB
from sqlalchemy import select
from telegram_listener import client, target_groups

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are a real estate parser specialized in Indian property markets (Mumbai, Bengaluru, Delhi NCR, etc.).\n"
    "Understand Indian financial terminology: 1 Cr = 1,00,00,000 (10 Million), 1 Lakh / Lac = 1,00,000 (100k), 1k = 1,000.\n"
    "Understand broker shorthand: 'nego' = negotiable, 'CP' = Channel Partner / Co-broker, '3bhk' = 3 Bedroom Hall Kitchen, 'full white' = cheque transaction.\n"
    "Classify messages that are festival greetings, admin rules, general chat, or generic spam as `is_valid_listing: False`.\n"
    "Identify BOTH sellers (offering properties) AND buyers/tenants (looking for properties, flatmates, roommates).\n"
    "For buyer requirements, set `listing_type` to 'BUYER'. For seller listings, set `listing_type` to 'SELLER'.\n"
    "ALWAYS extract locality/area from the message. Look for neighborhood names, society names, landmarks, or area references.\n"
    "If city is not explicitly mentioned, default to 'Mumbai'. If locality is not mentioned, use society/building name or null.\n"
    "Return ONLY valid JSON with EXACTLY these fields and types:\n"
    "{\n"
    '  "is_valid_listing": boolean,\n'
    '  "listing_type": string | null — "SELLER" if offering property/inventory, "BUYER" if searching/requirement/tenant looking,\n'
    '  "configuration": string | null — e.g. "1BHK", "2BHK", "3BHK", "4BHK+", "Penthouse", "Commercial", "Plot" or null,\n'
    '  "locality": string | null — neighborhood/society/landmark name or null,\n'
    '  "city": string | null — explicit city name, default "Mumbai" if not stated or null,\n'
    '  "area_sqft": integer | null — carpet/super built-up area in sq.ft or null,\n'
    '  "price_in_inr": number | null — converted numerical amount in INR (1.25 Cr = 12500000, 85 Lakhs = 8500000, 40k = 40000) or null,\n'
    '  "is_negotiable": boolean — NEVER null, use false if unknown,\n'
    '  "cp_welcome": boolean — NEVER null, use false if unknown,\n'
    '  "contact_phone": string | null — 10-digit Indian mobile number or null,\n'
    '  "broker_name": string | null — agent name if explicitly mentioned in post\n'
    "}\n"
    "Do not return any extra fields, markdown, or text outside the JSON object."
)

EXPORT_COLUMNS = [
    ("id", "ID"),
    ("listing_type", "Listing Type"),
    ("configuration", "Configuration"),
    ("locality", "Locality"),
    ("city", "City"),
    ("area_sqft", "Area (sqft)"),
    ("price_in_inr", "Price (INR)"),
    ("is_negotiable", "Negotiable"),
    ("cp_welcome", "CP Welcome"),
    ("contact_phone", "Phone"),
    ("broker_name", "Broker Name"),
    ("raw_text", "Raw Message"),
    ("sender_telegram_id", "Sender Telegram ID"),
    ("created_at", "Created At"),
    ("updated_at", "Updated At"),
]


def _format_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return value


async def fetch_messages(limit: int, output_path: str) -> None:
    if not target_groups:
        logger.error("No target groups configured.")
        return

    await client.start(phone=settings.telegram_phone_number)
    logger.info("Logged in to Telegram.")

    all_messages = []
    for group in target_groups:
        logger.info("Fetching up to %d messages from %s", limit, group)
        count = 0
        try:
            async for message in client.iter_messages(group, limit=limit):
                text = message.text or ""
                if len(text.strip()) < 15:
                    continue

                all_messages.append({
                    "id": message.id,
                    "group": group,
                    "sender_id": str(message.sender_id) if message.sender_id else "unknown",
                    "text": text,
                    "date": message.date.isoformat() if message.date else None,
                })
                count += 1
                if count % 50 == 0:
                    logger.info("Fetched %d messages from %s", count, group)
        except Exception as exc:
            logger.error("Failed to fetch from %s: %s", group, exc)

        logger.info("Fetched %d messages from %s", count, group)

    path = Path(output_path)
    path.write_text(json.dumps(all_messages, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Saved %d messages to %s", len(all_messages), path)

    await client.disconnect()


_nim_session = requests.Session()
_nim_executor = ThreadPoolExecutor(max_workers=3)


def _call_nim_sync(text: str) -> str | None:
    import http.client
    import json as _json
    import ssl

    context = ssl.create_default_context()
    conn = http.client.HTTPSConnection("integrate.api.nvidia.com", port=443, context=context, timeout=15)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.nim_api_key}",
    }
    body = _json.dumps({
        "model": settings.nim_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
        "top_p": 0.7,
        "max_tokens": 1024,
        "stream": False,
    }).encode("utf-8")

    last_exc = None
    for attempt in range(3):
        try:
            start = time.time()
            conn.request("POST", "/v1/chat/completions", body=body, headers=headers)
            resp = conn.getresponse()
            elapsed = time.time() - start
            logger.info("NIM API responded in %.2fs", elapsed)
            if resp.status != 200:
                logger.error("NIM API error: HTTP %d", resp.status)
                return None
            data = _json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
        except Exception as exc:
            last_exc = exc
            logger.warning("NIM API request attempt %d failed: %s: %s", attempt + 1, type(exc).__name__, exc)
            time.sleep(2 ** attempt)
        finally:
            try:
                conn.close()
            except Exception:
                pass
            conn = http.client.HTTPSConnection("integrate.api.nvidia.com", port=443, context=context, timeout=15)

    logger.error("NIM API request failed after retries: %s: %s", type(last_exc).__name__, last_exc)
    return None


async def _call_nim(text: str) -> str | None:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_nim_executor, _call_nim_sync, text)


def _is_likely_spam(text: str) -> bool:
    lowered = text.lower()
    spam_signals = [
        "t.me/",
        "https://",
        "http://",
        "join the group",
        "spamfree group",
        "see my bio",
        "free meets",
        "festival",
        "happy diwali",
        "happy new year",
        "good morning",
        "good evening",
        "admin alert",
        "pinned message",
    ]
    
    for signal in spam_signals:
        if signal in lowered:
            if _has_property_signals(lowered):
                continue
            return True
    return False


def _has_property_signals(text: str) -> bool:
    property_signals = [
        "bhk", "bedroom", "flat", "apartment", "villa", "plot", "land",
        "rent", "sale", "buy", "sell", "lease", "brokerage",
        "contact", "phone", "whatsapp", "₹", "rs.", "inr",
        "looking for", "needed", "required", "flatmate", "roommate",
        "furnished", "semi furnished", "unfurnished",
        "society", "complex", "building", "tower",
        "metro", "station", "railway", "highway",
        "deposit", "budget", "price",
        "family", "bachelor", "working professional",
    ]
    return any(signal in text for signal in property_signals)


def _is_buyer_requirement(text: str) -> bool:
    lowered = text.lower()
    buyer_signals = [
        "looking for",
        "needed",
        "required",
        "want to",
        "need a",
        "need an",
        "searching for",
        "flatmate needed",
        "roommate needed",
        "required in",
        "looking for a",
        "looking for an",
        "need flat",
        "need room",
        "want flat",
        "want room",
        "require a",
        "require an",
    ]
    return any(signal in lowered for signal in buyer_signals)


def _fallback_extract(text: str) -> ListingExtraction | None:
    phone_match = re.search(r"\b\d{10}\b", text)
    phone = phone_match.group(0) if phone_match else None
    if not phone and len(text.strip()) < 15:
        return None

    listing_type = "SELLER"
    if _is_buyer_requirement(text):
        listing_type = "BUYER"

    price_match = re.search(r"(?:₹|rs\.?|inr|price|budget|rent|deposit)\s*[-:]?\s*(\d+(?:\.\d+)?)\s*(cr|lac|lakh|k|thousand)?", text, re.IGNORECASE)
    price = None
    if price_match:
        val = float(price_match.group(1))
        suffix = (price_match.group(2) or "").lower()
        if suffix in ("cr",):
            price = val * 10_000_000
        elif suffix in ("lac", "lakh"):
            price = val * 100_000
        elif suffix in ("k", "thousand"):
            price = val * 1_000
        else:
            price = val

    config_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:bhk|bedroom|rk)\b", text, re.IGNORECASE)
    configuration = None
    if config_match:
        val = config_match.group(1)
        if "." in val:
            val = val.replace(".0", "")
        configuration = f"{val}BHK"

    locality = _extract_locality(text)

    return ListingExtraction(
        is_valid_listing=True,
        listing_type=listing_type,
        configuration=configuration,
        locality=locality,
        city="Mumbai",
        area_sqft=None,
        price_in_inr=price,
        is_negotiable=False,
        cp_welcome=False,
        contact_phone=phone,
        broker_name=None,
    )
    phone_match = re.search(r"\b\d{10}\b", text)
    phone = phone_match.group(0) if phone_match else None
    if not phone and len(text.strip()) < 15:
        return None

    price_match = re.search(r"(?:₹|rs\.?|inr|price|budget|rent|deposit)\s*[-:]?\s*(\d+(?:\.\d+)?)\s*(cr|lac|lakh|k|thousand)?", text, re.IGNORECASE)
    price = None
    if price_match:
        val = float(price_match.group(1))
        suffix = (price_match.group(2) or "").lower()
        if suffix in ("cr",):
            price = val * 10_000_000
        elif suffix in ("lac", "lakh"):
            price = val * 100_000
        elif suffix in ("k", "thousand"):
            price = val * 1_000
        else:
            price = val

    config_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:bhk|bedroom|rk)\b", text, re.IGNORECASE)
    configuration = None
    if config_match:
        val = config_match.group(1)
        if "." in val:
            val = val.replace(".0", "")
        configuration = f"{val}BHK"

    locality = _extract_locality(text)

    return ListingExtraction(
        is_valid_listing=True,
        listing_type="SELLER",
        configuration=configuration,
        locality=locality,
        city="Mumbai",
        area_sqft=None,
        price_in_inr=price,
        is_negotiable=False,
        cp_welcome=False,
        contact_phone=phone,
        broker_name=None,
    )


_KNOWN_AREAS = [
    "Bandra", "Andheri", "Powai", "Juhu", "Colaba", "Dadar", "Borivali", "Malad",
    "Goregaon", "Navi Mumbai", "Thane", "Parel", "Prabhadevi", "Santacruz", "Kalina",
    "Mahalaxmi", "Kandivali", "Veera Desai", "Azad Nagar", "Taloja", "Panvel",
    "Kharghar", "Balewadi", "Pune", "Delhi NCR", "Gurgaon", "Noida", "Vashi",
    "Nerul", "Khar", "Jogeshwari", "Vile Parle", "Grant Road", "Marine Lines",
    "Churchgate", "Lower Parel", "Worli", "Mahim", "CST", "Dahisar", "Mira Road",
    "Bhayandar", "Virar", "Palghar", "Panch Pakhdi", "Naigaon", "Khar West",
    "Khar East", "Juhu Tara", "Lokhandwala", "Oshiwara", "Versova", "Yari Road",
]


def _extract_locality(text: str) -> str | None:
    upper_text = text

    for area in _KNOWN_AREAS:
        pattern = re.compile(rf"\b{re.escape(area)}(?:\s+(?:West|East|North|South))?\b", re.IGNORECASE)
        match = pattern.search(upper_text)
        if match:
            found = match.group(0)
            found = re.sub(r"\s+", " ", found).strip()
            return found.title()

    society_match = re.search(
        r"([A-Za-z][A-Za-z0-9\s\.\-]+?)\s+(?:Society|Apartments|Complex|Building|Mansion|Tower|Heights|Plaza|Arcade)",
        upper_text,
        re.IGNORECASE,
    )
    if society_match:
        society = society_match.group(1).strip()
        society = re.sub(r"\s+", " ", society)
        if 3 <= len(society) <= 40:
            return society.title()

    area_match = re.search(
        r"(?:in|at|near|nearby|around)\s+([A-Za-z][A-Za-z0-9\s\.\-]+?)(?:,|\.|\n|\(|$)",
        upper_text,
        re.IGNORECASE,
    )
    if area_match:
        candidate = area_match.group(1).strip()
        candidate = re.sub(r"\s+", " ", candidate)
        candidate = candidate.strip(" .-")
        bad_words = [
            "available", "rent", "deposit", "brokerage", "contact", "flat", "bhk",
            "fully furnished", "semi furnished", "family", "bachelor", "working",
            "msg", "message", "whatsapp", "telegram", "link", "click", "follow",
        ]
        lowered = candidate.lower()
        if not any(bad in lowered for bad in bad_words) and 3 <= len(candidate) <= 40:
            return candidate.title()

    return None
    if locality_match:
        locality = locality_match.group(1).strip()
        locality = re.sub(r"\s+", " ", locality)
        if len(locality) > 40:
            locality = locality[:40]

    return ListingExtraction(
        is_valid_listing=True,
        listing_type="SELLER",
        configuration=configuration,
        locality=locality,
        city="Mumbai",
        area_sqft=None,
        price_in_inr=price,
        is_negotiable=False,
        cp_welcome=False,
        contact_phone=phone,
        broker_name=None,
    )


async def process_messages(input_path: str) -> None:
    await init_db()
    logger.info("Database initialized.")

    path = Path(input_path)
    if not path.exists():
        logger.error("File not found: %s", path)
        return

    messages = json.loads(path.read_text(encoding="utf-8"))
    logger.info("Loaded %d messages from %s", len(messages), path)

    saved = 0
    skipped = 0
    failed = 0

    for i, msg in enumerate(messages, 1):
        text = msg.get("text", "")
        sender_id = msg.get("sender_id", "unknown")
        logger.info("Processing %d/%d from sender %s (%d chars)", i, len(messages), sender_id, len(text))

        if _is_likely_spam(text):
            logger.info("  -> Skipped: spam signal detected")
            skipped += 1
            continue

        parsed = _fallback_extract(text)
        if parsed and parsed.is_valid_listing and (parsed.contact_phone or parsed.configuration or parsed.price_in_inr):
            logger.info("  -> Local parsed: %s | %s | %s", parsed.configuration or "N/A", parsed.city or "N/A", parsed.contact_phone or "no phone")
            await save_or_update_listing(data=parsed, raw_text=text, sender_id=sender_id)
            saved += 1
            continue

        content = await _call_nim(text)
        if not content:
            logger.info("  -> AI failed and local found nothing, skipping")
            failed += 1
            continue

        try:
            parsed = ListingExtraction.model_validate_json(content)
        except Exception as exc:
            logger.error("  -> Skipped: JSON parse error: %s", exc)
            skipped += 1
            continue

        if not parsed.is_valid_listing:
            logger.info("  -> Skipped: not a valid listing")
            skipped += 1
            continue

        if parsed.is_negotiable is None:
            parsed.is_negotiable = False
        if parsed.cp_welcome is None:
            parsed.cp_welcome = False

        await save_or_update_listing(data=parsed, raw_text=text, sender_id=sender_id)
        logger.info("  -> SAVED: %s | %s | %s | %s", parsed.listing_type or "N/A", parsed.configuration or "N/A", parsed.city or "N/A", parsed.contact_phone or "no phone")
        saved += 1
        time.sleep(0.5)

    logger.info("Processing complete. Saved: %d, Skipped: %d, Failed: %d", saved, skipped, failed)


async def export_csv(output_path: str) -> None:
    await init_db()
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(PropertyListingDB).order_by(PropertyListingDB.created_at.desc())
        )
        rows = result.scalars().all()

    if not rows:
        logger.info("No listings found to export.")
        return

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(f"listings_export_{timestamp}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([col_name for _, col_name in EXPORT_COLUMNS])
        for row in rows:
            writer.writerow([_format_value(getattr(row, attr)) for attr, _ in EXPORT_COLUMNS])

    logger.info("Exported %d listings to %s", len(rows), path)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Telegram real estate listing tool")
    subparsers = parser.add_subparsers(dest="command")

    fetch_parser = subparsers.add_parser("fetch", help="Fetch messages from Telegram to JSON")
    fetch_parser.add_argument("--limit", type=int, default=100, help="Messages per group")
    fetch_parser.add_argument("--output", type=str, default="messages.json", help="Output JSON file")

    process_parser = subparsers.add_parser("process", help="Process JSON through AI and save to DB")
    process_parser.add_argument("--input", type=str, default="messages.json", help="Input JSON file")

    export_parser = subparsers.add_parser("export", help="Export database to CSV")
    export_parser.add_argument("--output", type=str, default="listings.csv", help="Output CSV file")

    all_parser = subparsers.add_parser("all", help="Run fetch -> process -> export")
    all_parser.add_argument("--limit", type=int, default=100, help="Messages per group")
    all_parser.add_argument("--json-output", type=str, default="messages.json", help="Intermediate JSON file")
    all_parser.add_argument("--csv-output", type=str, default="listings.csv", help="Final CSV file")

    args = parser.parse_args()

    if args.command == "fetch":
        asyncio.run(fetch_messages(args.limit, args.output))
    elif args.command == "process":
        asyncio.run(process_messages(args.input))
    elif args.command == "export":
        asyncio.run(export_csv(args.output))
    elif args.command == "all":
        asyncio.run(fetch_messages(args.limit, args.json_output))
        asyncio.run(process_messages(args.json_output))
        asyncio.run(export_csv(args.csv_output))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
