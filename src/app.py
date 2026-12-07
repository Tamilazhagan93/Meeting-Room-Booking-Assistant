"""Streamlit UI for the Meeting Room Booking Assistant.
Run:  streamlit run src/app.py
"""
import asyncio
import atexit
import json
import os
import threading
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from google import genai          # noqa: E402
from agent import MODEL, BookingAgent   # noqa: E402
from mcp_client import MCPClient  # noqa: E402

st.set_page_config(page_title="Meeting Room Assistant", page_icon="🗓️", layout="wide")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
EMPLOYEES = json.loads((DATA_DIR / "employees.json").read_text(encoding="utf-8"))
QUICK_PROMPTS = [
    "Which rooms can hold 6 people with video call?",
    "I'm E101. Book Everest on 11 Jan 2027, 10:00–11:00, design review, 3 people.",
    "I'm E103. Book Nilgiri on 11 Jan 2027, 10:30–11:30, for 6 people.",
    "I'm E102. Book Everest on 11 Jan 2027, 3–4 PM, for 8 people.",
    "I'm E101. Cancel my Everest booking.",
]
ICONS = {"THINK": "🧠", "ACT": "🔧", "OBSERVE": "👁️", "DONE": "✅"}


# ------------------------------------------------------------------ MCP runtime
class Runtime:
    """Streamlit re-runs this script on every click, so the MCP server connection lives in
    a background thread with its own asyncio loop and is shared by all browser sessions."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.mcp = MCPClient()
        self._ready = threading.Event()
        self._error = None
        self._stop = None
        self._future = asyncio.run_coroutine_threadsafe(self._lifecycle(), self.loop)
        if not self._ready.wait(30) or self._error:
            raise RuntimeError(f"Could not start the MCP server: {self._error}")

    async def _lifecycle(self):
        # connect and close happen in the same task, so the stdio session shuts down cleanly
        self._stop = asyncio.Event()
        try:
            await self.mcp.connect()
        except Exception as exc:           # noqa: BLE001
            self._error = exc
            self._ready.set()
            return
        self._ready.set()
        await self._stop.wait()
        await self.mcp.close()

    def run(self, coro, timeout=120):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        try:
            self.loop.call_soon_threadsafe(self._stop.set)
            self._future.result(10)
        except Exception:                  # noqa: BLE001
            pass


@st.cache_resource(show_spinner="Starting MCP server…")
def get_runtime():
    rt = Runtime()
    atexit.register(rt.close)
    return rt


def fetch_rooms(rt):
    out = rt.run(rt.mcp.call_tool("list_rooms", {}))
    rooms = json.loads(out.text)["rooms"]
    return pd.DataFrame([{"Room": r["name"], "Seats": r["capacity"], "Floor": r["floor"],
                          "Features": ", ".join(f.replace("_", " ") for f in r["features"])}
                         for r in rooms])


def fetch_bookings(rt):
    rows = []
    for e in EMPLOYEES:
        out = rt.run(rt.mcp.call_tool("list_my_bookings", {"employee_id": e["id"]}))
        for b in json.loads(out.text)["bookings"]:
            rows.append({"Date": b["date"], "Time": f"{b['start_time']}–{b['end_time']}",
                         "Room": b["room"], "Booked by": f"{e['id']} {e['name']}",
                         "People": b["attendees"], "Title": b["title"], "ID": b["booking_id"]})
    return pd.DataFrame(rows).sort_values(["Date", "Time", "Room"]) if rows else pd.DataFrame(
        columns=["Date", "Time", "Room", "Booked by", "People", "Title", "ID"])


# ---------------------------------------------------------------------- helpers
def show_trace(events):
    with st.expander(f"Agent steps ({sum(1 for e in events if e[1] == 'ACT')} tool calls)"):
        for step, kind, text in events:
            if kind == "DONE":
                continue
            bad = kind == "OBSERVE" and text.startswith("ERROR")
            icon = "⚠️" if bad else ICONS.get(kind, "•")
            st.markdown(f"**{icon} Step {step} · {kind.title()}**")
            st.code(text, language=None, wrap_lines=True)


def queue_prompt(prompt):
    st.session_state.pending = prompt


def reset_chat():
    st.session_state.messages = []
    st.session_state.history = []


# --------------------------------------------------------------------- sidebar
rt = get_runtime()

with st.sidebar:
    st.header("⚙️ Settings")
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if api_key:
        st.success("Gemini API key loaded from environment")
    else:
        api_key = st.text_input("Gemini API key", type="password",
                                help="Or set GEMINI_API_KEY in .env")
    st.caption(f"Model: `{MODEL}`")
    st.caption(f"Server date (TODAY): `{os.environ.get('TODAY', '2027-01-04')}`")
    st.divider()
    st.button("🧹 Clear chat", on_click=reset_chat, width="stretch")
    if st.button("♻️ Reset demo data", width="stretch",
                 help="Restarts the MCP server: all new bookings are lost, seed data comes back"):
        rt.close()
        get_runtime.clear()
        reset_chat()
        st.rerun()
    st.divider()
    st.caption("Rules: Mon–Fri · 09:00–19:00 · 30-min steps · 30 min–3 h · no overlaps · "
               "capacity · max 30 days ahead · only the owner can cancel.")

if "messages" not in st.session_state:
    reset_chat()

# ------------------------------------------------------------------------ page
st.title("🗓️ Meeting Room Assistant")
st.caption("Book rooms in plain English. Every rule is enforced by the MCP server, "
           "so double-booking can't happen.")

col_chat, col_info = st.columns([3, 2], gap="large")

with col_chat:
    box = st.container(height=540, border=True)
    typed = st.chat_input("e.g. I'm E101. Book Everest on 11 Jan 2027, 10–11, 3 people",
                          disabled=not api_key)
    prompt = typed or st.session_state.pop("pending", None)
    if not api_key:
        st.info("Add your Gemini API key in the sidebar to start chatting.")

    with box:
        if not st.session_state.messages and not prompt:
            st.markdown("👋 Hi! Tell me your **employee ID**, the **room**, **date**, **time** and "
                        "**number of people**. Try a sample request on the right →")
        for m in st.session_state.messages:
            with st.chat_message(m["role"]):
                st.markdown(m["content"])
                if m.get("trace"):
                    show_trace(m["trace"])

        if prompt and api_key:
            with st.chat_message("user"):
                st.markdown(prompt)
            st.session_state.messages.append({"role": "user", "content": prompt})

            with st.chat_message("assistant"):
                events, history = [], st.session_state.history
                n_before = len(history)
                try:
                    with st.spinner("Thinking…"):
                        agent = BookingAgent(rt.mcp, llm=genai.Client(api_key=api_key), verbose=False)
                        answer = rt.run(agent.run(prompt, history,
                                                  on_event=lambda s, k, t: events.append((s, k, t))))
                    answer = answer or "(no reply)"
                except Exception as exc:       # noqa: BLE001  bad key, quota, network ...
                    del history[n_before:]     # drop a half-finished turn from the history
                    answer = f"⚠️ Something went wrong: `{type(exc).__name__}: {exc}`"
                st.markdown(answer)
                if events:
                    show_trace(events)
            st.session_state.messages.append({"role": "assistant", "content": answer, "trace": events})

# this panel is built AFTER the chat is processed, so it always shows fresh bookings
with col_info:
    tab_book, tab_rooms, tab_try = st.tabs(["📅 Bookings", "🏢 Rooms", "💡 Try these"])
    with tab_book:
        df = fetch_bookings(rt)
        st.dataframe(df, hide_index=True, width="stretch")
        st.caption(f"{len(df)} booking(s) · refreshes after every message")
    with tab_rooms:
        st.dataframe(fetch_rooms(rt), hide_index=True, width="stretch")
    with tab_try:
        st.caption("Run them in order: request 2 affects request 3.")
        for i, q in enumerate(QUICK_PROMPTS, 1):
            st.button(q, key=f"q{i}", on_click=queue_prompt, args=(q,), width="stretch",
                      disabled=not api_key)
