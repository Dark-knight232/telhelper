import asyncio
import json
import logging
from typing import Optional

import httpx

from config import settings
from schemas import ListingExtraction

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are a real estate parser specialized in Indian property markets (Mumbai, Bengaluru, Delhi NCR, etc.).\n"
    "Understand Indian financial terminology: 1 Cr = 1,00,00,000 (10 Million), 1 Lakh / Lac = 1,00,000 (100k), 1k = 1,000.\n"
    "Understand broker shorthand: 'nego' = negotiable, 'CP' = Channel Partner / Co-broker, '3bhk' = 3 Bedroom Hall Kitchen, 'full white' = cheque transaction.\n"
    "Classify messages that are festival greetings, admin rules, general chat, or generic spam as `is_valid_listing: False`.\n"
    "Return ONLY valid JSON with EXACTLY these fields and types:\n"
    "{\n"
    '  "is_valid_listing": boolean,\n'
    '  "listing_type": string | null — "SELLER" or "BUYER" or null,\n'
    '  "configuration": string | null — e.g. "1BHK", "2BHK", "3BHK", "4BHK+", "Penthouse", "Commercial", "Plot" or null,\n'
    '  "locality": string | null — neighborhood or micro-market name or null,\n'
    '  "city": string | null — explicit city name, default "Mumbai" if not stated or null,\n'
    '  "area_sqft": integer | null — carpet/super built-up area in sq.ft or null,\n'
    '  "price_in_inr": number | null — converted numerical amount in INR (1.25 Cr = 12500000, 85 Lakhs = 8500000, 40k = 40000) or null,\n'
    '  "is_negotiable": boolean — NEVER null, use false if unknown,\n'
    '  "cp_welcome": boolean — NEVER null, use false if unknown,\n'
    '  "contact_phone": string | null — 10-digit Indian mobile number or null,\n'
    '  "broker_name": string | null — agent name if explicitly mentioned or null\n'
    "}\n"
    "Do not return any extra fields, markdown, or text outside the JSON object."
)

_semaphore = asyncio.Semaphore(2)


async def _call_nim(text: str) -> Optional[str]:
    url = "https://integrate.api.nvidia.com/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.nim_api_key}",
    }
    payload = {
        "model": settings.nim_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
        "top_p": 0.7,
        "max_tokens": 1024,
        "stream": False,
    }

    last_exc = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(http2=False, timeout=httpx.Timeout(30.0)) as client:
                resp = await client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                logger.info("NIM API responded with HTTP %d", resp.status_code)
                return data["choices"][0]["message"]["content"]
        except Exception as exc:
            last_exc = exc
            logger.warning("NIM API request attempt %d failed: %s: %s", attempt + 1, type(exc).__name__, exc)
            await asyncio.sleep(2 ** attempt)

    logger.error("NIM API request failed after retries: %s: %s", type(last_exc).__name__, last_exc)
    return None


async def parse_broker_message(raw_text: str) -> Optional[ListingExtraction]:
    async with _semaphore:
        try:
            content = await _call_nim(raw_text)
            if not content:
                return None
            result = ListingExtraction.model_validate_json(content)
            if result.is_negotiable is None:
                result.is_negotiable = False
            if result.cp_welcome is None:
                result.cp_welcome = False
            return result
        except Exception as exc:
            logger.error("Failed to parse broker message: %s", exc)
            return None
