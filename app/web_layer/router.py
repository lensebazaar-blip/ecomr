from fastapi import APIRouter, Form, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, RedirectResponse

from app.ai_layer.assistant import Assistant
from app.ai_layer.concurrent import ChatCoordinator
from app.config import get_settings
from app.data_layer.database import get_session_factory
from app.data_layer.repositories import CartRepo, ChatRepo, OrderRepo, ProductRepo, UserRepo
from app.model_layer.orm import User
from app.security_layer.auth import verify_session_token
from app.security_layer.hashing import hash_password
from app.security_layer.dependencies import (
    SessionDep,
    Shopper,
    authenticate,
    clear_session_cookie,
    redirect_as,
    set_session_cookie,
)

router = APIRouter()
assistant = Assistant()
coordinator = ChatCoordinator()


def _templates():
    from app.main import TEMPLATES

    return TEMPLATES


def _ctx(request: Request, user: User | None, extra: dict | None = None) -> dict:
    data = {
        "request": request,
        "user": user,
        "is_guest": bool(user and user.guest_token),
        "title": "Ecomr",
    }
    if extra:
        data.update(extra)
    return data


@router.get("/", response_class=HTMLResponse)
async def catalog(
    request: Request,
    session: SessionDep,
    user: Shopper,
    q: str | None = None,
    category: str | None = None,
):
    products = await ProductRepo(session).list_products(q=q, category=category)
    categories = await ProductRepo(session).categories()
    cart = await CartRepo(session).items(user.id)
    return _templates().TemplateResponse(
        request,
        "catalog.html",
        _ctx(
            request,
            user,
            {
                "products": products,
                "categories": categories,
                "q": q or "",
                "category": category or "",
                "cart_count": sum(i.quantity for i in cart),
            },
        ),
    )


@router.get("/product/{product_id}", response_class=HTMLResponse)
async def product_detail(request: Request, product_id: int, session: SessionDep, user: Shopper):
    product = await ProductRepo(session).get(product_id)
    if not product:
        return _templates().TemplateResponse(request, "404.html", _ctx(request, user), status_code=404)
    cart = await CartRepo(session).items(user.id)
    return _templates().TemplateResponse(
        request,
        "product.html",
        _ctx(request, user, {"product": product, "cart_count": sum(i.quantity for i in cart)}),
    )


@router.post("/cart/add/{product_id}")
async def cart_add(product_id: int, session: SessionDep, user: Shopper, next: str = "/"):
    product = await ProductRepo(session).get(product_id)
    if product:
        await CartRepo(session).add(user.id, product_id, 1)
        await session.commit()
    return redirect_as(user, next)


@router.post("/cart/update/{product_id}")
async def cart_update(product_id: int, session: SessionDep, user: Shopper, quantity: int = Form(...)):
    await CartRepo(session).set_quantity(user.id, product_id, quantity)
    await session.commit()
    return redirect_as(user, "/cart")


@router.get("/cart", response_class=HTMLResponse)
async def cart_view(request: Request, session: SessionDep, user: Shopper):
    items = await CartRepo(session).items(user.id)
    total = sum(i.product.price_cents * i.quantity for i in items)
    return _templates().TemplateResponse(
        request,
        "cart.html",
        _ctx(request, user, {"items": items, "total": total, "cart_count": sum(i.quantity for i in items)}),
    )


@router.post("/checkout")
async def checkout(session: SessionDep, user: Shopper):
    items = await CartRepo(session).items(user.id)
    if not items:
        return redirect_as(user, "/cart")
    order = await OrderRepo(session).create_from_cart(user.id, items)
    await CartRepo(session).clear(user.id)
    await session.commit()
    return redirect_as(user, f"/orders/{order.id}")


@router.get("/orders", response_class=HTMLResponse)
async def orders(request: Request, session: SessionDep, user: Shopper):
    rows = await OrderRepo(session).for_user(user.id)
    cart = await CartRepo(session).items(user.id)
    return _templates().TemplateResponse(
        request,
        "orders.html",
        _ctx(request, user, {"orders": rows, "cart_count": sum(i.quantity for i in cart)}),
    )


@router.get("/orders/{order_id}", response_class=HTMLResponse)
async def order_detail(request: Request, order_id: int, session: SessionDep, user: Shopper):
    rows = await OrderRepo(session).for_user(user.id)
    order = next((o for o in rows if o.id == order_id), None)
    if not order:
        return _templates().TemplateResponse(request, "404.html", _ctx(request, user), status_code=404)
    cart = await CartRepo(session).items(user.id)
    return _templates().TemplateResponse(
        request,
        "order_detail.html",
        _ctx(request, user, {"order": order, "cart_count": sum(i.quantity for i in cart)}),
    )


@router.get("/account", response_class=HTMLResponse)
async def account(request: Request, session: SessionDep, user: Shopper):
    cart = await CartRepo(session).items(user.id)
    return _templates().TemplateResponse(
        request,
        "account.html",
        _ctx(request, user, {"cart_count": sum(i.quantity for i in cart), "error": None}),
    )


@router.post("/account/register")
async def register(
    request: Request,
    session: SessionDep,
    user: Shopper,
    email: str = Form(...),
    password: str = Form(...),
    display_name: str = Form(...),
):
    email = email.strip().lower()
    if len(password) < 8:
        cart = await CartRepo(session).items(user.id)
        return _templates().TemplateResponse(
            request,
            "account.html",
            _ctx(request, user, {"cart_count": sum(i.quantity for i in cart), "error": "Password must be 8+ characters."}),
            status_code=400,
        )
    existing = await UserRepo(session).by_email(email)
    if existing and not existing.guest_token:
        cart = await CartRepo(session).items(user.id)
        return _templates().TemplateResponse(
            request,
            "account.html",
            _ctx(request, user, {"cart_count": sum(i.quantity for i in cart), "error": "That email is already registered."}),
            status_code=400,
        )
    user.email = email
    user.hashed_password = hash_password(password)
    user.display_name = display_name.strip() or "Shopper"
    user.guest_token = None
    await session.commit()
    response = RedirectResponse("/account", status_code=303)
    set_session_cookie(response, user.id)
    return response


@router.post("/account/login")
async def login(session: SessionDep, email: str = Form(...), password: str = Form(...)):
    found = await authenticate(session, email.strip().lower(), password)
    response = RedirectResponse("/account" if found else "/account?error=1", status_code=303)
    if found:
        set_session_cookie(response, found.id)
    return response


@router.post("/account/logout")
async def logout():
    response = RedirectResponse("/", status_code=303)
    clear_session_cookie(response)
    return response


@router.get("/api/chat")
async def chat_state(session: SessionDep, user: Shopper):
    convos = await ChatRepo(session).conversations(user.id)
    if not convos:
        first = await ChatRepo(session).create(user.id, "Shopping help")
        await session.commit()
        convos = [first]
    return {
        "conversations": [
            {
                "id": c.id,
                "title": c.title,
                "messages": [{"id": m.id, "role": m.role, "content": m.content} for m in c.messages],
            }
            for c in convos
        ]
    }


@router.post("/api/chat/new")
async def chat_new(session: SessionDep, user: Shopper):
    convos = await ChatRepo(session).conversations(user.id)
    title = f"Chat {len(convos) + 1}"
    conv = await ChatRepo(session).create(user.id, title)
    await session.commit()
    return {"id": conv.id, "title": conv.title, "messages": []}


@router.post("/api/chat/send")
async def chat_send(session: SessionDep, user: Shopper, payload: dict):
    content = (payload.get("content") or "").strip()
    conversation_id = payload.get("conversation_id")
    if not content:
        return {"error": "empty"}
    repo = ChatRepo(session)
    conv = None
    if conversation_id:
        conv = await repo.get(int(conversation_id), user.id)
    if conv is None:
        conv = await repo.create(user.id, content[:40])
        await session.commit()
    user_msg = await repo.add_message(conv.id, "user", content)
    await session.commit()

    products = await ProductRepo(session).list_products()
    history = [{"role": m.role, "content": m.content} for m in conv.messages]

    async def _work() -> str:
        return await assistant.reply(content, products, history)

    reply_text = await coordinator.run(conv.id, _work)
    assistant_msg = await repo.add_message(conv.id, "assistant", reply_text)
    if conv.title in {"Shopping help", f"Chat {conv.id}"} or conv.title.startswith("Chat "):
        conv.title = content[:48]
    await session.commit()
    return {
        "conversation_id": conv.id,
        "user": {"id": user_msg.id, "role": "user", "content": content},
        "assistant": {"id": assistant_msg.id, "role": "assistant", "content": reply_text},
    }


@router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket):
    await websocket.accept()
    settings = get_settings()
    token = websocket.cookies.get(settings.session_cookie)
    user_id = verify_session_token(token) if token else None
    if user_id is None:
        await websocket.close(code=4401)
        return
    try:
        while True:
            data = await websocket.receive_json()
            content = (data.get("content") or "").strip()
            conversation_id = data.get("conversation_id")
            if not content:
                continue
            async with get_session_factory()() as session:
                user = await UserRepo(session).by_id(user_id)
                if not user:
                    await websocket.send_json({"error": "no user"})
                    continue
                repo = ChatRepo(session)
                conv = await repo.get(int(conversation_id), user.id) if conversation_id else None
                if conv is None:
                    conv = await repo.create(user.id, content[:40])
                await repo.add_message(conv.id, "user", content)
                await session.commit()
                products = await ProductRepo(session).list_products()
                history = [{"role": m.role, "content": m.content} for m in conv.messages]

                async def _work() -> str:
                    return await assistant.reply(content, products, history)

                reply_text = await coordinator.run(conv.id, _work)
                await repo.add_message(conv.id, "assistant", reply_text)
                if conv.title.startswith("Chat ") or conv.title == "Shopping help":
                    conv.title = content[:48]
                await session.commit()
                await websocket.send_json(
                    {
                        "conversation_id": conv.id,
                        "title": conv.title,
                        "assistant": {"role": "assistant", "content": reply_text},
                    }
                )
    except WebSocketDisconnect:
        return
    except Exception:
        await websocket.close()
