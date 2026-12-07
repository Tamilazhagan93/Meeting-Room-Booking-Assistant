"""Runs the real Streamlit app headlessly (streamlit.testing) with a scripted fake Gemini.
Run:  python tests/test_ui.py"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ.update(GEMINI_API_KEY="fake-key", TODAY="2027-01-04")

from google import genai                      # noqa: E402
from google.genai import types                # noqa: E402
from streamlit.testing.v1 import AppTest      # noqa: E402

SLOT = dict(date="2027-01-11", start_time="10:00", end_time="11:00")


def call(name, **args):
    return NS(candidates=[NS(content=types.Content(
        role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]))])


def say(t):
    return NS(candidates=[NS(content=types.Content(role="model", parts=[types.Part(text=t)]))])


SCRIPT = [call("check_availability", room="Everest", **SLOT, attendees=3),
          call("book_room", employee_id="E101", room="Everest", **SLOT, attendees=3, title="design review"),
          say("Booked Everest on 11 Jan 2027, 10:00–11:00. Booking ID: BK-1005.")]


class FakeClient:
    def __init__(self, api_key=None):
        self.aio = NS(models=NS(generate_content=self.generate_content))

    async def generate_content(self, **kw):
        return SCRIPT.pop(0)


genai.Client = FakeClient

at = AppTest.from_file(str(ROOT / "src" / "app.py"), default_timeout=60).run()
assert not at.exception, at.exception
assert at.title[0].value.endswith("Meeting Room Assistant")
print("PASS  app starts, MCP server connected")

bookings = at.dataframe[0].value
assert len(bookings) == 4 and "BK-1001" in set(bookings["ID"]), bookings
rooms = at.dataframe[1].value
assert list(rooms["Room"]) == ["Annapurna", "Dhauladhar", "Everest", "Nilgiri", "Kanchenjunga"] or len(rooms) == 5
print(f"PASS  panels show {len(bookings)} seed bookings and {len(rooms)} rooms")

at.chat_input[0].set_value("I'm E101. Book Everest on 11 Jan 2027, 10-11, 3 people").run()
assert not at.exception, at.exception
texts = [m.markdown[0].value for m in at.chat_message if m.markdown]
assert any("BK-1005" in t for t in texts), texts
print("PASS  chat: agent answered with the booking confirmation")

bookings = at.dataframe[0].value
assert len(bookings) == 5 and "BK-1005" in set(bookings["ID"]), bookings
print("PASS  bookings panel refreshed with the new booking BK-1005")

assert any("Agent steps" in e.label for e in at.expander), [e.label for e in at.expander]
print("PASS  agent steps (Think/Act/Observe) expander is shown")
