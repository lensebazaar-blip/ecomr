from __future__ import annotations

import json
import re

import httpx

from app.config import get_settings
from app.model_layer.orm import Product


class Assistant:
    """Product-aware shopping assistant. Uses OpenAI when configured, otherwise local catalog reasoning."""

    def __init__(self) -> None:
        self.settings = get_settings()

    async def reply(self, user_text: str, products: list[Product], history: list[dict[str, str]]) -> str:
        if self.settings.openai_api_key:
            try:
                return await self._openai_reply(user_text, products, history)
            except Exception:
                return self._local_reply(user_text, products)
        return self._local_reply(user_text, products)

    def _catalog_blob(self, products: list[Product]) -> str:
        rows = [
            {
                "id": p.id,
                "name": p.name,
                "sku": p.sku,
                "category": p.category,
                "price_usd": round(p.price_cents / 100, 2),
                "inventory": p.inventory,
                "description": p.description,
            }
            for p in products
        ]
        return json.dumps(rows)

    async def _openai_reply(self, user_text: str, products: list[Product], history: list[dict[str, str]]) -> str:
        system = (
            "You are Ecomr's in-store shopping assistant. Stay concise. "
            "Recommend only products from this catalog JSON. Mention prices in USD.\n"
            f"{self._catalog_blob(products)}"
        )
        messages = [{"role": "system", "content": system}]
        messages.extend(history[-8:])
        messages.append({"role": "user", "content": user_text})
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                json={"model": self.settings.openai_model, "messages": messages, "temperature": 0.4},
            )
            response.raise_for_status()
            data = response.json()
        return data["choices"][0]["message"]["content"].strip()

    def _local_reply(self, user_text: str, products: list[Product]) -> str:
        text = user_text.lower()
        if re.search(r"\b(hi|hello|hey)\b", text):
            return (
                "Hi — I'm here while you shop. Ask about lenses, bags, filters, or lighting. "
                "You can keep browsing; this chat stays open on the side."
            )
        scored: list[tuple[int, Product]] = []
        tokens = set(re.findall(r"[a-z0-9]+", text))
        for product in products:
            hay = f"{product.name} {product.category} {product.description} {product.sku}".lower()
            score = sum(1 for t in tokens if t in hay and len(t) > 2)
            if "cheap" in text or "budget" in text:
                score += 2 if product.price_cents < 15000 else 0
            if "portrait" in text and "portrait" in hay:
                score += 3
            if "travel" in text and ("street" in hay or "sling" in hay):
                score += 3
            if score:
                scored.append((score, product))
        scored.sort(key=lambda pair: (-pair[0], pair[1].price_cents))
        if not scored:
            names = ", ".join(p.name for p in products[:4])
            return (
                "I can help with the current catalog. Try asking about portraits, travel kits, "
                f"or storage. In stock now: {names}."
            )
        top = scored[:3]
        lines = ["Here's what fits from the live catalog:"]
        for _, product in top:
            price = f"${product.price_cents / 100:.2f}"
            lines.append(f"• {product.name} ({product.sku}) — {price}. {product.description}")
        lines.append("Open a product on the left to add it to your cart without leaving this chat.")
        return "\n".join(lines)
