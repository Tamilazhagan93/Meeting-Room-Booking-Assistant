# Meeting Room Booking Assistant

Employees book meeting rooms in plain English. A **Gemini agent** talks to your own
**MCP server** (through an **MCP client**) that owns the room data and enforces every booking rule,
so double-booking is impossible.

Built in **Python 3.10+**.

![Architecture](docs/architecture.svg)

## The three parts

| Part | File | Job |
|---|---|---|
| **MCP server** | `src/server.py` | Owns rooms, employees and bookings. Enforces **all** rules. Exposes tools over **stdio**. |
| **MCP client** | `src/mcp_client.py` | Starts the server, `initialize`s, lists tools, returns them as `{name, description, input_schema}`; the agent wraps these as Gemini function declarations, calls tools, closes cleanly. |
| **Agent** | `src/agent.py` | Gemini loop **Think → Act → Observe**, `MAX_STEPS = 8`. Gets every tool from the MCP client. |

Tools: `list_rooms`, `check_availability`, `find_available_rooms`, `book_room`, `cancel_booking`
(plus `list_my_bookings`, so an employee can cancel without remembering a booking ID, and the ID still comes from a tool result).

## Flow

```mermaid
sequenceDiagram
    participant E as Employee
    participant A as Agent (Gemini loop)
    participant C as Gemini API
    participant M as MCP Client
    participant S as MCP Server

    Note over A,S: Startup: client spawns server over stdio, lists tools
    E->>A: "I'm E101. Book Everest on 11 Jan 2027, 10-11, 3 people"
    loop Think → Act → Observe (max 8 steps)
        A->>C: contents + function declarations
        C-->>A: function_call (or final text)
        A->>M: call_tool(name, args)
        M->>S: JSON-RPC tools/call
        S-->>M: result (or isError: true + reason)
        M-->>A: ToolOutcome(text, is_error)
        A->>C: function_response ('error' key if isError)
    end
    A-->>E: "Booked Everest, 11 Jan 2027, 10:00–11:00, ID BK-1005"
```

Typical happy path: `check_availability` → `book_room` → confirmation.
Typical rejection path: `check_availability` (busy / too small) → `find_available_rooms` → suggest a free room → wait for the employee to agree.

## How each expected behaviour is met

| # | Behaviour | Where |
|---|---|---|
| 1 | Check before booking | System prompt rule 1; `book_room` description says "only after `check_availability`". The server still re-checks, so a skipped check can't cause a double booking. |
| 2 | Suggest alternatives | `find_available_rooms` returns free rooms that fit (smallest first); error messages point to it. |
| 3 | Ask, don't guess | System prompt rule 3. The server also rejects unknown employee IDs and bad dates/times. |
| 4 | Never invent IDs | System prompt rule 4. Booking IDs are minted only by the server (`BK-1005`…). Unknown IDs and rooms are rejected. |
| 5 | Confirm clearly | System prompt rule 5: room, date, time, booking ID. |
| 6 | Explain rejections | Server returns `isError: true` + reason + next step. The client keeps the flag and the agent passes it back to Gemini as an `error` function response, which explains in simple words. |

## Server rules (all enforced in `server.py`)

1. Mon–Fri, 09:00–19:00 only.
2. 30-minute steps; length 30 min to 3 hours.
3. No overlap in the same room. Back-to-back is fine (10:00–11:00 doesn't block 11:00).
4. Attendees ≤ room capacity.
5. Date must be in the future and at most 30 days after `TODAY`.
6. Only the employee who made a booking can cancel it.
7. Every rejection is `isError: true` with a reason and a next step, e.g.
   `Nilgiri is busy 10:00–11:00. Try find_available_rooms for another room.`

**No double-booking:** the overlap check and the insert run in one synchronous block with no `await` between them, so two requests can never both pass the check.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt                       # installs google-genai; pins mcp<2 (stable FastMCP API)
cp .env.example .env                                  # then put your GEMINI_API_KEY in it
```

### `TODAY` matters
The server's "today" comes from the `TODAY` env var (default `2027-01-04`).
Rule 5 allows at most 30 days ahead, so **11 Jan 2027 is only bookable if `TODAY` is on or after 12 Dec 2026**.
With the real date (7 Dec 2026) the test requests would be correctly rejected as "too far ahead".
"Future" means a date **after** `TODAY` (same-day booking isn't allowed because the server has no clock time).

## Run the web UI (Streamlit)

```bash
streamlit run src/app.py
```

Opens at http://localhost:8501.

- **Left:** chat with the assistant. Under every reply, an **Agent steps** expander shows the Think → Act → Observe trace (tool calls and what the server answered; rejections are marked ⚠️).
- **Right:** live **Bookings** table (refreshes after every message), **Rooms** table, and **Try these** buttons for the sample requests.
- **Sidebar:** Gemini API key (only asked for if `GEMINI_API_KEY` isn't in `.env`), clear chat, and **Reset demo data** (restarts the MCP server so seed data comes back).

How it fits together: Streamlit re-runs the script on every click, so the MCP client and server live in a background thread (`Runtime` in `src/app.py`) that is cached once and shared by all browser tabs. Each browser session keeps its own chat history; the bookings are shared, as in a real office.

## Run in the terminal

```bash
python src/main.py --demo      # runs the sample requests, shows Think/Act/Observe trace
python src/main.py             # interactive chat
python src/main.py --quiet     # chat without the trace
```

## Tests (no API key needed)

```bash
python tests/test_server.py       # 26 checks: every rule, via the real MCP client + stdio server
python tests/test_agent_loop.py   # loop works; stops at MAX_STEPS = 8 (scripted fake LLM)
python tests/test_ui.py           # runs the Streamlit app headlessly with a fake LLM
```

## Test data (`data/`)

Generated with an LLM, then adjusted so the sample requests exercise each rule.

**Rooms**: Everest (6, video, whiteboard) · Nilgiri (10, video, projector) · Kanchenjunga (12, video, projector, whiteboard) · Annapurna (4, whiteboard) · Dhauladhar (2, video)

**Employees**: E101 Asha Raman · E102 Rahul Iyer · E103 Meena Krishnan · E104 Karthik Subbu · E105 Divya Nair

**Seed bookings (11–12 Jan 2027)**: Nilgiri 10:00–11:00 (E104) · Kanchenjunga 14:00–16:00 (E105) · Everest 13:00–14:00 (E103) · Annapurna 09:00–10:00 on 12 Jan (E102)

## The sample requests and what should happen

| # | Employee says | Expected |
|---|---|---|
| 1 | "Which rooms can hold 6 people with video call?" | `list_rooms(min_capacity=6, features=[video_call])` → **Everest, Nilgiri, Kanchenjunga**. No availability check, so the agent should say availability depends on date/time. |
| 2 | "I'm E101. Book Everest on 11 Jan 2027, 10:00–11:00, design review, 3 people." | `check_availability` → free → `book_room` → **confirmed with booking ID** (`BK-1005`). |
| 3 | "I'm E103. Book Nilgiri on 11 Jan 2027, 10:30–11:30, for 6 people." | Rejected: *Nilgiri is busy 10:00–11:00.* Agent calls `find_available_rooms` and suggests **Kanchenjunga** (Everest is taken by #2). |
| 4 | "I'm E102. Book Everest on 11 Jan 2027, 3–4 PM, for 8 people." | Rejected: *Everest holds 6 people but 8 are coming.* Agent suggests **Nilgiri** (Kanchenjunga is busy 14:00–16:00). |

Requests run in order inside one MCP session, so #2's booking affects #3. Bookings live in memory and reset when the server restarts (swap `BOOKINGS` for a database to persist them).

Also try: "Book a room tomorrow" (agent should ask for ID, time, attendees), "Cancel my Everest booking" (as E101, then as E102 to see the owner-only rule).

## Project layout

```
meeting-room-assistant/
├── README.md
├── requirements.txt
├── .env.example
├── docs/architecture.svg
├── data/            rooms.json  employees.json  bookings.json
├── src/             server.py   mcp_client.py   agent.py   main.py   app.py (Streamlit UI)
└── tests/           test_server.py   test_agent_loop.py   test_ui.py
```

## Notes
- Server logs go to **stderr**; stdout carries the MCP JSON-RPC stream, so never `print()` to stdout in `server.py`.
- Default model is `gemini-2.5-flash`; change it with `GEMINI_MODEL` (any Gemini model that supports function calling).
- The Gemini-driven demo (`--demo`) needs an API key. I verified the server rules, client and loop locally; run the demo once with your key to see Gemini's actual wording.
