import hashlib
from datetime import datetime, timedelta, timezone
import logging
from typing import Optional

from sqlalchemy import and_, func, select, update, inspect
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from config import settings
from schemas import Base, ListingExtraction, PropertyListingDB

logger = logging.getLogger(__name__)


engine: AsyncEngine = create_async_engine(settings.database_url, echo=False, future=True)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _generate_hash_key(data: ListingExtraction) -> str:
    raw = f"{data.locality or ''}:{data.configuration or ''}:{data.price_in_inr or ''}:{data.contact_phone or ''}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        def check_tables(connection):
            tables = Base.metadata.tables.keys()
            if "property_listings" not in tables:
                raise RuntimeError("property_listings table was not created")
            inspector = inspect(connection)
            existing = inspector.get_table_names()
            if "property_listings" not in existing:
                raise RuntimeError("property_listings table missing after create_all")
        await conn.run_sync(check_tables)
        logger.info("Database tables verified.")


async def save_or_update_listing(
    data: ListingExtraction, raw_text: str, sender_id: str
) -> Optional[PropertyListingDB]:
    hash_key = _generate_hash_key(data)
    async with AsyncSessionLocal() as session:
        try:
            now = datetime.now(timezone.utc)
            thirty_days_ago = now - timedelta(days=30)

            stmt = select(PropertyListingDB).where(
                and_(
                    PropertyListingDB.hash_key == hash_key,
                    PropertyListingDB.created_at >= thirty_days_ago,
                )
            )
            result = await session.execute(stmt)
            existing = result.scalar_one_or_none()

            if existing:
                await session.execute(
                    update(PropertyListingDB)
                    .where(PropertyListingDB.id == existing.id)
                    .values(updated_at=now, raw_text=raw_text)
                )
                await session.commit()
                print(f"[DB] Updated existing listing id={existing.id} hash={hash_key}")
                return existing

            record = PropertyListingDB(
                hash_key=hash_key,
                raw_text=raw_text,
                sender_telegram_id=sender_id,
                is_valid_listing=data.is_valid_listing,
                listing_type=data.listing_type,
                configuration=data.configuration,
                locality=data.locality,
                city=data.city,
                area_sqft=data.area_sqft,
                price_in_inr=data.price_in_inr,
                is_negotiable=data.is_negotiable,
                cp_welcome=data.cp_welcome,
                contact_phone=data.contact_phone,
                broker_name=data.broker_name,
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)

            if data.is_valid_listing and data.listing_type in ("SELLER", "BUYER"):
                label = data.listing_type
                details = []
                if data.configuration:
                    details.append(data.configuration)
                if data.locality:
                    details.append(data.locality)
                if data.city:
                    details.append(data.city)
                if data.price_in_inr:
                    details.append(f"INR {data.price_in_inr:,.0f}")
                if data.contact_phone:
                    details.append(data.contact_phone)
                summary = " | ".join(details)
                print(f"[DB] New {label} listing added: {summary} (hash={hash_key})")

            return record
        except Exception:
            await session.rollback()
            raise


async def close_db() -> None:
    await engine.dispose()
