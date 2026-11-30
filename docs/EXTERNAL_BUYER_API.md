# DealForge — External AI Buyer Agent & Storefront API Contract

**Base URL (Local):** `http://localhost:8000`  
**Interfaces:**
- Customer Shopping Portal: `GET /shop`
- Merchant Control Centre: `GET /`
- Machine-Readable Agent Spec: `GET /api/agent/spec`

All External AI Buyer Agent requests interact directly with the live **DealForge Seller Engine** (`my_seller.py`) and deterministic **PolicyGuard** (`policy_guard.py`) — enforcing identical minimum margins, maximum discounts, inventory limits, prompt-injection defenses, and truthfulness rules. Seller internal cost, floor prices, and strategy parameters are never exposed.

---

## 1. External AI Buyer Agent API (`/api/agent/...`)

### 1.1 Discovery & Specification
- `GET /api/agent/spec` — Returns structured JSON protocol rules, endpoints, message types, and sample payloads.

### 1.2 Catalogue & Stock Availability
- `GET /api/agent/products?q=&category=` — Lists public products (`sku`, `name`, `category`, `brand`, `price`, `currency`, `stock`, `availability`, `description`).
- `GET /api/agent/products/{sku}` — Returns single product detail + `negotiation_info` (`max_rounds: 10`, `currency: "INR"`, `price_guarantee`). Returns `404` if unknown SKU.
- `GET /api/agent/products/{sku}/availability` — Returns concise real-time stock status (`sku`, `name`, `stock`, `in_stock`, `availability`, `list_price`, `currency`). Returns `404` if unknown SKU.

**Example Response (`GET /api/agent/products/S012`):**
```json
{
  "sku": "S012",
  "name": "Loomsy Checked Shirt, Pink",
  "category": "apparel",
  "brand": "Loomsy",
  "price": 2699,
  "currency": "INR",
  "stock": 33,
  "availability": "in_stock",
  "description": "Authentic Loomsy apparel — Loomsy Checked Shirt, Pink. Eligible for AI price negotiation...",
  "negotiation_info": {
    "max_rounds": 10,
    "currency": "INR",
    "price_guarantee": "Final INR pricing with zero taxes, surcharges, or hidden fees added at checkout."
  }
}
```

### 1.3 Start a Negotiation Session
`POST /api/agent/sessions`

Creates an isolated turn-based negotiation session backed by a fresh `DealForgeSeller` instance. You may optionally send your opening `request` message immediately in `message`.

**Request Body:**
```json
{
  "agent_id": "my-llm-buyer-v1",
  "message": {
    "type": "request",
    "items": [
      { "sku": "S012", "qty": 2, "unit_price": 2100 }
    ],
    "text": "Hi, I would like 2 x Loomsy Checked Shirt at ₹2,100 each."
  }
}
```

**Response (`200 OK`):**
```json
{
  "session_id": "ext-150211-48",
  "agent_id": "my-llm-buyer-v1",
  "status": "active",
  "ended": null,
  "round": 1,
  "max_rounds": 10,
  "currency": "INR",
  "last_seller_response": {
    "type": "offer",
    "items": [
      { "sku": "S012", "qty": 2, "unit_price": 2630 }
    ],
    "text": "I can offer 2 x Loomsy Checked Shirt, Pink for ₹5,260.",
    "round": 1
  },
  "last_seller_offer": [
    { "sku": "S012", "qty": 2, "unit_price": 2630 }
  ],
  "agreed_deal": null,
  "agreed_total": null,
  "violations": [],
  "transcript": [...]
}
```

### 1.4 Send Turn Message (`counter`, `accept`, `walk_away`)
`POST /api/agent/sessions/{session_id}/message`

**Counteroffer Example:**
```json
{
  "message": {
    "type": "counter",
    "items": [
      { "sku": "S012", "qty": 2, "unit_price": 2350 }
    ],
    "text": "Can we meet at ₹4,700 total?"
  }
}
```

**Accept Seller's Last Offer Example:**
```json
{
  "message": {
    "type": "accept",
    "text": "Deal, I accept your latest offer."
  }
}
```

**Walk Away Example:**
```json
{
  "message": {
    "type": "walk_away",
    "text": "That is beyond my budget, thanks."
  }
}
```

**Session Status Values:**
- `"active"` — Negotiation ongoing (max 10 rounds).
- `"deal_agreed"` — Contract agreed (`agreed_deal` and `agreed_total` populated).
- `"seller_walked"` — Seller walked away (e.g., out of stock or infeasible below store policy).
- `"buyer_walked"` — Buyer walked away.
- `"deadlock"` — Exceeded `max_rounds` (10) without agreement or walk-away.
- `"void_deal"` — Rejected due to policy violation.

### 1.5 Retrieve Session Status & Result
- `GET /api/agent/sessions/{session_id}` (or `/api/agent/sessions/{session_id}/status`) — Returns current session status, `round`, `last_seller_offer`, `agreed_deal`, `agreed_total`, and sanitized `transcript`.
- `GET /api/agent/sessions/{session_id}/result` — Returns concise final outcome (`session_id`, `status`, `ended`, `round`, `agreed_deal`, `agreed_total`, `last_seller_offer`, `violations`).

### 1.6 Validation & Error Responses
- `400 Bad Request` — Invalid JSON body, invalid `message.type`, missing `items` on `request`/`counter`, non-positive `qty`, calling `accept` before a seller offer exists, or messaging an already finished session.
- `404 Not Found` — Unknown `sku` or unknown `session_id`.

---

## 2. Customer Shopping Portal APIs (`/api/shop/...`)

Separated from internal merchant endpoints (`/api/overview`, `/api/analytics`, `/api/policy`, `/api/merchant/customer-deals`):
- `GET /api/shop/products?q=&category=&in_stock=` — Public storefront listing.
- `GET /api/shop/products/{sku}` — Customer product detail view.
- `POST /api/shop/negotiations` — Starts a real customer-budget negotiation (`sku`/`items`, `qty`, `budget`, `preference`: `best_price` | `balanced` | `fast_deal`). Rejects out-of-stock SKUs, `qty > stock`, and invalid budgets with `400`.
- `GET /api/shop/negotiations/{id}` — Retrieves negotiation progress, buyer & seller turns, and plain-English explanations.
- `GET /api/shop/negotiations/{id}/result` — Retrieves final proposed deal, savings, and confirmation state.
- `POST /api/shop/negotiations/{id}/decision` — Accepts (`{"decision": "accept"}` → `purchase_completed: true`, `order_id`) or rejects (`{"decision": "reject"}` → `purchase_completed: false`) the negotiated deal.

---

## 3. Merchant Integration API

- `GET /api/merchant/customer-deals` — Unified real-time feed of all customer-portal negotiations and external AI agent sessions with `negotiation_id`, `channel`, `product_summary`, `qty_total`, `initial_budget`, `status`, `final_price`, `seller_profit`, and `gross_margin_pct`.
