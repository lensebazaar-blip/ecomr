# Ecomr

FastAPI ecommerce storefront with a **persistent side chat**. Shoppers browse, cart, and checkout on the left while one or more assistant threads stay open on the right and run concurrently.

## Layers

| Layer | Role |
| --- | --- |
| `app/web_layer` | HTML storefront, cart/account routes, REST + WebSocket chat |
| `app/data_layer` | Async SQLAlchemy engine, repositories, catalog seed |
| `app/model_layer` | ORM entities and Pydantic schemas |
| `app/security_layer` | Password hashing, signed session cookies, guest shoppers |
| `app/ai_layer` | Product-aware assistant and per-conversation concurrency locks |

Chats are stored per shopper (guest cookie or registered account) and survive page changes because the rail is part of the shared layout. Multiple threads can generate replies at the same time; a coordinator serializes messages inside a single thread.

## Local run

```bash
./scripts/install.sh
./scripts/run_dev.sh
```

Open http://127.0.0.1:8000 — catalog on the left, live chat on the right.

Optional: set `OPENAI_API_KEY` to use an LLM; otherwise the assistant answers from the live catalog.

## Tests

```bash
python3 -m pytest -q
```

## Rocky Linux server

`deploy/rocky-linux-setup.sh` installs Python 3.12, a venv, systemd (`deploy/ecomr.service`), and nginx with WebSocket upgrade (`deploy/nginx.conf`). Copy the repo to the host, then run that script as root.
