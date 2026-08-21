# TeleHelper

Telegram real estate listing collector for Mumbai/NCR property groups. Fetches messages from Telegram, extracts structured listings via AI + local parser, and exports to CSV.

## Setup

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Copy `.env.example` to `.env` and fill in your values:
```bash
copy .env.example .env
```

3. Edit `.env`:
```env
TELEGRAM_API_ID=your_api_id
TELEGRAM_API_HASH=your_api_hash
TELEGRAM_PHONE_NUMBER=+1234567890
TELEGRAM_TARGET_GROUPS=group1,group2,group3
NIM_API_KEY=your_nvidia_api_key
DATABASE_URL=sqlite+aiosqlite:///./the_book.db
```

Get Telegram API credentials from https://my.telegram.org/apps

## Usage

### One-command pipeline (recommended)
```bash
python run.py all --limit 20
```
Fetches up to 20 messages per group, processes them through AI, and exports to CSV.

### Individual steps
```bash
# Step 1: Fetch raw messages from Telegram
python run.py fetch --limit 50

# Step 2: Process messages through AI and save to database
python run.py process

# Step 3: Export database to CSV
python run.py export
```

## How It Works

1. **Fetch** — connects to Telegram and pulls recent messages from configured groups
2. **Process** — each message is parsed locally first; if it finds a phone/BHK/price, it saves immediately. Otherwise, the message goes to NVIDIA NIM AI for structured extraction
3. **Export** — all listings are exported to a timestamped CSV file

## Features

- **Local-first parsing** — extracts phone numbers, BHK, price, and locality instantly without AI calls
- **AI fallback** — NVIDIA NIM LLM for complex messages
- **Spam filtering** — removes obvious junk (links, greetings, promos) while preserving property signals
- **Buyer + Seller detection** — captures both listings and requirements
- **Locality extraction** — identifies areas like Andheri, Bandra, Parel, etc.
- **Deduplication** — uses hash keys to avoid duplicate listings within 30 days

## Output

CSV columns:
- ID, Listing Type, Configuration, Locality, City
- Area (sqft), Price (INR), Negotiable, CP Welcome
- Phone, Broker Name, Raw Message
- Sender Telegram ID, Created At, Updated At

## Notes

- The AI may occasionally timeout on certain messages; the local parser acts as fallback
- Buyer messages are tagged as `BUYER` (requirements, flatmate searches)
- Seller messages are tagged as `SELLER` (rentals, sales)
- Locality is populated when detected, left blank when not found in the message

## Troubleshooting

- **"No such table: property_listings"** — run `python run.py all --limit 10` to recreate the database
- **AI timeouts** — normal on slow networks; local parser handles most messages
- **Empty locality** — some messages don't mention areas; locality is optional
- **0 messages from a group** — verify the group name in `.env` and that you're a member
