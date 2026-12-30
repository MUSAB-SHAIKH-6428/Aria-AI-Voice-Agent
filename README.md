# Aria: AI voice support agent for Aura Skincare

Customers talk to Aria in the browser (English, Hindi, Hinglish) to check orders, cancel them, ask about policies or request human support. Managers control how Aria speaks from a dashboard.

## Who the Manager Dashboard helps (Option A)

It helps the manager without any developer intervention. It is a simple dashboard which displays :

- Total Calls Handled
- Resolution Rate (%)
- Follow Up Needed Calls
- Total Orders in System (It counts delivered too)

It submits the entire history with transcription and call agent status.

## Architecture

```mermaid
flowchart LR
  C[Customer / Manager] --> F[React + TypeScript on Vercel]
  F <-->|voice| V[Vapi]
  F -->|REST| B[FastAPI on Render]
  V -->|tool calls| B
  B -->|sync assistant settings| V
  B --> D[(Supabase Postgres)]
```

## Features

- Order lookup and cancellation, verified by order ID + last 4 phone digits
- Only `Processing` orders can be cancelled, enforced by the backend
- Temporary lockout after repeated failed verification
- Call records, transcripts and tool logs
- Manager controls: speed, tone, voice, language, reply length, custom instructions (apply from the next call)

## Setup

Needs Python (see `.python-version`), [uv](https://docs.astral.sh/uv/), Node 22+, a Postgres/Supabase database and a Vapi account.

1. Database: run in this order
   `sql_scripts/create_orders.sql`, `create_call.sql`, `create_tools.sql`, `create_transcript_messages.sql`, `create_manager_settings.sql`, then `migrations/001_*.sql`, `002_*.sql`.
2. Copy `.env.example` to `.env` in the repo root and fill it in. Backend and frontend both read it.
3. Backend:
   ```bash
   uv sync
   uv run uvicorn ai_talking_agent.main:app --reload
   ```
4. Frontend:
   ```bash
   cd frontend
   npm ci
   npm run dev
   ```

### Vapi tools

Create three API request tools. Each needs the `X-Aria-Tool-Secret` header and `?vapi_call_id={{call.id}}` on the URL.

| Tool | Path | Body |
|---|---|---|
| `get_order_details` | `/tools/get-order-details` | `order_id`, `phone_last4` |
| `cancel_order` | `/tools/cancel-order` | `order_id`, `phone_last4`, `confirmed` (boolean) |
| `transfer_to_human` | `/tools/transfer-to-human` | `reason`, `summary`, `order_id` (optional) |

Check this against your dashboard: field names must match exactly.

## Tests

```bash
uv run --with pytest --with httpx pytest
cd frontend && node --test tests/vapiHelpers.test.ts
```

## Known limitations

- Replies can take several seconds (speech and endpointing latency)
- Human handoff only logs a request
- Rate limiting is in memory and resets on restart