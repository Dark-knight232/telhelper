from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class ListingExtraction(BaseModel):
    is_valid_listing: bool = Field(
        description="True if the message is a real property listing or requirement; False if spam, greeting, or meta-chat"
    )
    listing_type: Optional[str] = Field(
        default=None,
        description="'SELLER' if offering property/inventory, 'BUYER' if searching/requirement",
    )
    configuration: Optional[str] = Field(
        default=None,
        description="e.g., '1BHK', '2BHK', '3BHK', '4BHK+', 'Penthouse', 'Commercial', 'Plot'",
    )
    locality: Optional[str] = Field(
        default=None,
        description="Micro-market or neighborhood name, e.g., 'Bandra West', 'Indiranagar', 'DLF Phase 5'",
    )
    city: Optional[str] = Field(
        default=None,
        description="Default 'Mumbai' if unstated, otherwise explicitly stated city",
    )
    area_sqft: Optional[int] = Field(
        default=None,
        description="Carpet/super built-up area in sq.ft converted to integer",
    )
    price_in_inr: Optional[float] = Field(
        default=None,
        description="Converted raw numerical amount in INR. Convert shorthand: 1.25 Cr -> 12500000, 85 Lakhs -> 8500000, 40k -> 40000",
    )
    is_negotiable: bool = Field(
        default=False,
        description="True if text contains 'nego', 'negotiable', 'flexibility'",
    )
    cp_welcome: bool = Field(
        default=False,
        description="True if text explicitly mentions 'CP welcome', 'co-broking', 'side by side', or broker sharing",
    )
    contact_phone: Optional[str] = Field(
        default=None,
        description="Extracted 10-digit Indian phone/mobile number from text",
    )
    broker_name: Optional[str] = Field(
        default=None,
        description="Agent name if explicitly mentioned in post",
    )


class PropertyListingDB(Base):
    __tablename__ = "property_listings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    hash_key = Column(String(64), unique=True, nullable=False, index=True)
    raw_text = Column(Text, nullable=False)
    sender_telegram_id = Column(String(64), nullable=False)
    is_valid_listing = Column(Boolean, nullable=False)
    listing_type = Column(String(16), nullable=True)
    configuration = Column(String(32), nullable=True)
    locality = Column(String(128), nullable=True)
    city = Column(String(64), nullable=True)
    area_sqft = Column(Integer, nullable=True)
    price_in_inr = Column(Float, nullable=True)
    is_negotiable = Column(Boolean, nullable=False, default=False)
    cp_welcome = Column(Boolean, nullable=False, default=False)
    contact_phone = Column(String(32), nullable=True)
    broker_name = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
