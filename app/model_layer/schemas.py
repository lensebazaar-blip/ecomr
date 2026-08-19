from datetime import datetime

from pydantic import BaseModel, Field


class ProductOut(BaseModel):
    id: int
    sku: str
    name: str
    category: str
    description: str
    price_cents: int
    inventory: int
    image_emoji: str

    model_config = {"from_attributes": True}


class CartItemOut(BaseModel):
    id: int
    product: ProductOut
    quantity: int

    model_config = {"from_attributes": True}


class UserOut(BaseModel):
    id: int
    email: str
    display_name: str
    is_guest: bool = False

    model_config = {"from_attributes": True}


class RegisterIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8)
    display_name: str = Field(min_length=1, max_length=120)


class LoginIn(BaseModel):
    email: str
    password: str


class ChatMessageOut(BaseModel):
    id: int
    role: str
    content: str
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


class ConversationOut(BaseModel):
    id: int
    title: str
    messages: list[ChatMessageOut] = []

    model_config = {"from_attributes": True}


class ChatSendIn(BaseModel):
    conversation_id: int | None = None
    content: str = Field(min_length=1, max_length=4000)


class OrderOut(BaseModel):
    id: int
    total_cents: int
    status: str
    created_at: datetime | None = None

    model_config = {"from_attributes": True}
