from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.model_layer.orm import CartItem, ChatMessage, Conversation, Order, OrderItem, Product, User


class UserRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def by_id(self, user_id: int) -> User | None:
        return await self.session.get(User, user_id)

    async def by_email(self, email: str) -> User | None:
        result = await self.session.execute(select(User).where(User.email == email.lower()))
        return result.scalar_one_or_none()

    async def by_guest_token(self, token: str) -> User | None:
        result = await self.session.execute(select(User).where(User.guest_token == token))
        return result.scalar_one_or_none()

    async def create(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        return user


class ProductRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_products(self, q: str | None = None, category: str | None = None) -> list[Product]:
        stmt = select(Product).order_by(Product.name)
        if q:
            like = f"%{q.lower()}%"
            stmt = stmt.where(or_(Product.name.ilike(like), Product.description.ilike(like)))
        if category:
            stmt = stmt.where(Product.category == category)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get(self, product_id: int) -> Product | None:
        return await self.session.get(Product, product_id)

    async def categories(self) -> list[str]:
        result = await self.session.execute(select(Product.category).distinct().order_by(Product.category))
        return [row[0] for row in result.all()]

    async def count(self) -> int:
        result = await self.session.execute(select(func.count()).select_from(Product))
        return int(result.scalar_one())


class CartRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def items(self, user_id: int) -> list[CartItem]:
        result = await self.session.execute(
            select(CartItem)
            .options(selectinload(CartItem.product))
            .where(CartItem.user_id == user_id)
            .order_by(CartItem.id)
        )
        return list(result.scalars().all())

    async def add(self, user_id: int, product_id: int, quantity: int = 1) -> CartItem:
        result = await self.session.execute(
            select(CartItem).where(CartItem.user_id == user_id, CartItem.product_id == product_id)
        )
        item = result.scalar_one_or_none()
        if item:
            item.quantity += quantity
        else:
            item = CartItem(user_id=user_id, product_id=product_id, quantity=quantity)
            self.session.add(item)
        await self.session.flush()
        return item

    async def set_quantity(self, user_id: int, product_id: int, quantity: int) -> None:
        result = await self.session.execute(
            select(CartItem).where(CartItem.user_id == user_id, CartItem.product_id == product_id)
        )
        item = result.scalar_one_or_none()
        if not item:
            return
        if quantity <= 0:
            await self.session.delete(item)
        else:
            item.quantity = quantity
        await self.session.flush()

    async def clear(self, user_id: int) -> None:
        items = await self.items(user_id)
        for item in items:
            await self.session.delete(item)
        await self.session.flush()


class OrderRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_from_cart(self, user_id: int, cart_items: list[CartItem]) -> Order:
        total = sum(i.product.price_cents * i.quantity for i in cart_items)
        order = Order(user_id=user_id, total_cents=total, status="placed")
        self.session.add(order)
        await self.session.flush()
        for item in cart_items:
            self.session.add(
                OrderItem(
                    order_id=order.id,
                    product_id=item.product_id,
                    quantity=item.quantity,
                    unit_price_cents=item.product.price_cents,
                )
            )
            item.product.inventory = max(0, item.product.inventory - item.quantity)
        await self.session.flush()
        return order

    async def for_user(self, user_id: int) -> list[Order]:
        result = await self.session.execute(
            select(Order)
            .options(selectinload(Order.items).selectinload(OrderItem.product))
            .where(Order.user_id == user_id)
            .order_by(Order.id.desc())
        )
        return list(result.scalars().all())


class ChatRepo:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def conversations(self, user_id: int) -> list[Conversation]:
        result = await self.session.execute(
            select(Conversation)
            .options(selectinload(Conversation.messages))
            .where(Conversation.user_id == user_id)
            .order_by(Conversation.id.desc())
        )
        return list(result.scalars().all())

    async def get(self, conversation_id: int, user_id: int) -> Conversation | None:
        result = await self.session.execute(
            select(Conversation)
            .options(selectinload(Conversation.messages))
            .where(Conversation.id == conversation_id, Conversation.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def create(self, user_id: int, title: str = "Shopping help") -> Conversation:
        conv = Conversation(user_id=user_id, title=title)
        self.session.add(conv)
        await self.session.flush()
        result = await self.session.execute(
            select(Conversation).options(selectinload(Conversation.messages)).where(Conversation.id == conv.id)
        )
        return result.scalar_one()

    async def add_message(self, conversation_id: int, role: str, content: str) -> ChatMessage:
        msg = ChatMessage(conversation_id=conversation_id, role=role, content=content)
        self.session.add(msg)
        await self.session.flush()
        return msg
