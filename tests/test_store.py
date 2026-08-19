def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_catalog_and_side_chat_shell(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "Live chat" in page.text
    assert "24mm" in page.text
    assert "chat-rail" in page.text


def test_search_filter(client):
    page = client.get("/", params={"q": "portrait"})
    assert page.status_code == 200
    assert "85mm" in page.text


def test_cart_checkout_flow(client):
    listed = client.get("/")
    assert listed.status_code == 200
    add = client.post("/cart/add/1?next=/cart", follow_redirects=True)
    assert add.status_code == 200
    assert "Cart" in add.text
    checkout = client.post("/checkout", follow_redirects=True)
    assert checkout.status_code == 200
    assert "Order #" in checkout.text


def test_concurrent_chat_threads(client):
    first = client.post("/api/chat/send", json={"content": "I need a portrait lens"})
    assert first.status_code == 200
    body = first.json()
    assert "assistant" in body
    assert "85mm" in body["assistant"]["content"] or "Portrait" in body["assistant"]["content"]

    second_thread = client.post("/api/chat/new").json()
    second = client.post(
        "/api/chat/send",
        json={"conversation_id": second_thread["id"], "content": "budget storage card"},
    )
    assert second.status_code == 200
    assert "256GB" in second.json()["assistant"]["content"] or "Card" in second.json()["assistant"]["content"]

    state = client.get("/api/chat").json()
    assert len(state["conversations"]) >= 2


def test_register_and_session(client):
    page = client.post(
        "/account/register",
        data={"email": "shopper@example.com", "password": "secret123", "display_name": "Sam"},
        follow_redirects=True,
    )
    assert page.status_code == 200
    assert "Signed in as" in page.text
    assert "Sam" in page.text
