from sqlalchemy.ext.asyncio import AsyncSession

from app.data_layer.repositories import ProductRepo
from app.model_layer.orm import Product

CATALOG = [
    {
        "sku": "LENS-24-PRIME",
        "name": "24mm f/1.8 Street Prime",
        "category": "Lenses",
        "description": "Wide, fast, and quiet AF. Ideal for travel and documentary work.",
        "price_cents": 79900,
        "inventory": 12,
        "image_emoji": "📷",
    },
    {
        "sku": "LENS-50-CLASSIC",
        "name": "50mm f/1.4 Classic",
        "category": "Lenses",
        "description": "The everyday portrait lens with creamy bokeh and low flare.",
        "price_cents": 64900,
        "inventory": 20,
        "image_emoji": "🎯",
    },
    {
        "sku": "LENS-85-PORTRAIT",
        "name": "85mm f/1.4 Portrait",
        "category": "Lenses",
        "description": "Compression and isolation for studio and outdoor portraits.",
        "price_cents": 119900,
        "inventory": 8,
        "image_emoji": "👤",
    },
    {
        "sku": "FILT-CPL-77",
        "name": "77mm Circular Polarizer",
        "category": "Filters",
        "description": "Cuts glare on glass and water; deepens skies without a color cast.",
        "price_cents": 8900,
        "inventory": 40,
        "image_emoji": "🔵",
    },
    {
        "sku": "BAG-SLING-PRO",
        "name": "Sling Bag Pro",
        "category": "Bags",
        "description": "Carry a body plus two primes. Weather-resistant shell and laptop sleeve.",
        "price_cents": 12900,
        "inventory": 18,
        "image_emoji": "🎒",
    },
    {
        "sku": "STRAP-PEAK",
        "name": "Peak Comfort Strap",
        "category": "Accessories",
        "description": "Quick-release, padded, and rated for full-frame bodies.",
        "price_cents": 3900,
        "inventory": 50,
        "image_emoji": "🪢",
    },
    {
        "sku": "LIGHT-LED-MINI",
        "name": "Mini LED Panel",
        "category": "Lighting",
        "description": "Bi-color pocket light with magnetic mounts for run-and-gun interviews.",
        "price_cents": 15900,
        "inventory": 25,
        "image_emoji": "💡",
    },
    {
        "sku": "CARD-SD-256",
        "name": "256GB UHS-II Card",
        "category": "Storage",
        "description": "Sustained write for 4K bursts. Includes recovery software license.",
        "price_cents": 7900,
        "inventory": 60,
        "image_emoji": "💾",
    },
]


async def seed_catalog(session: AsyncSession) -> None:
    repo = ProductRepo(session)
    if await repo.count():
        return
    for row in CATALOG:
        session.add(Product(**row))
    await session.commit()
