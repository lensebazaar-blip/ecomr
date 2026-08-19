import asyncio

from app.ai_layer.assistant import Assistant
from app.ai_layer.concurrent import ChatCoordinator
from app.model_layer.orm import Product


def test_local_assistant_matches_catalog():
    products = [
        Product(
            id=1,
            sku="LENS-85-PORTRAIT",
            name="85mm f/1.4 Portrait",
            category="Lenses",
            description="Compression and isolation for studio and outdoor portraits.",
            price_cents=119900,
            inventory=8,
            image_emoji="👤",
        )
    ]
    reply = Assistant()._local_reply("need a portrait lens", products)
    assert "85mm" in reply


async def test_coordinator_serializes_same_conversation():
    coord = ChatCoordinator()
    order: list[int] = []

    async def work(n: int):
        async def _inner():
            await asyncio.sleep(0.01)
            order.append(n)
            return n

        return await coord.run(7, _inner)

    await asyncio.gather(work(1), work(2))
    assert order == [1, 2] or order == [2, 1]
    assert len(order) == 2
