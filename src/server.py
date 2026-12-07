"""MCP server: owns the room data and enforces EVERY booking rule.

Transport: stdio.  Never print to stdout here (it carries the JSON-RPC stream);
all logging goes to stderr.

Rules enforced (the agent can never bypass them):
  1. Mon-Fri, 09:00-19:00 only
  2. 30-minute steps, duration 30 min .. 3 hours
  3. No overlap in the same room (back-to-back is fine)
  4. attendees <= room capacity
  5. Date must be after TODAY and at most 30 days after TODAY
  6. Only the booking owner can cancel
  7. Every rejection -> isError: true, with the reason and a next step
"""
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TODAY = date.fromisoformat(os.environ.get("TODAY", "2027-01-04"))

OPEN_MIN, CLOSE_MIN = 9 * 60, 19 * 60          # 09:00 .. 19:00
STEP_MIN, MIN_DURATION, MAX_DURATION = 30, 30, 180
MAX_DAYS_AHEAD = 30

mcp = FastMCP("meeting-rooms")


# --------------------------------------------------------------------------- data
def _load(name):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


ROOMS = {r["name"].lower(): r for r in _load("rooms.json")}
EMPLOYEES = {e["id"].upper(): e for e in _load("employees.json")}
BOOKINGS = {b["id"]: b for b in _load("bookings.json")}      # in-memory store
_next_id = max(int(b["id"].split("-")[1]) for b in BOOKINGS.values()) + 1
KNOWN_FEATURES = sorted({f for r in ROOMS.values() for f in r["features"]})


def log(msg):
    print(f"[server] {msg}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------------ helpers
def fail(message):
    """Raise a tool error -> the MCP SDK turns it into a result with isError: true."""
    log(f"REJECT: {message}")
    raise ToolError(message)


def fmt(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_time(value, label):
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value).strip())
    if not m:
        fail(f"{label} '{value}' is not a valid time. Use 24-hour HH:MM, for example 14:30.")
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_date(value):
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        fail(f"Date '{value}' is not valid. Use YYYY-MM-DD, for example 2027-01-11.")


def get_employee(employee_id):
    emp = EMPLOYEES.get(str(employee_id).strip().upper())
    if not emp:
        fail(f"Employee ID '{employee_id}' was not found. Ask the employee for their correct ID.")
    return emp


def get_room(name):
    room = ROOMS.get(str(name).strip().lower())
    if not room:
        names = ", ".join(r["name"] for r in ROOMS.values())
        fail(f"Room '{name}' does not exist. Use list_rooms. Known rooms: {names}.")
    return room


def validate_slot(date_s, start_s, end_s):
    """Rules 1, 2 and 5. Returns (date, start_min, end_min)."""
    day = parse_date(date_s)
    start = parse_time(start_s, "Start time")
    end = parse_time(end_s, "End time")

    if day <= TODAY:
        fail(f"{day} is not in the future (today is {TODAY}). Ask for a later date.")
    latest = TODAY + timedelta(days=MAX_DAYS_AHEAD)
    if day > latest:
        fail(f"{day} is too far ahead. Rooms can be booked at most {MAX_DAYS_AHEAD} days ahead "
             f"(latest allowed date: {latest}). Ask for an earlier date.")
    if day.weekday() >= 5:
        fail(f"{day} is a {day.strftime('%A')}. Rooms can only be booked Monday to Friday. "
             f"Ask for a weekday.")
    if start % STEP_MIN or end % STEP_MIN:
        fail("Times must be in 30-minute steps (for example 10:00 or 10:30). "
             "Ask for a start and end time on the hour or half hour.")
    if end <= start:
        fail("The end time must be after the start time. Ask the employee to confirm both times.")
    if start < OPEN_MIN or end > CLOSE_MIN:
        fail(f"Bookings are only allowed between {fmt(OPEN_MIN)} and {fmt(CLOSE_MIN)}. "
             f"Ask for a time inside those hours.")
    duration = end - start
    if duration < MIN_DURATION:
        fail("A booking must be at least 30 minutes long.")
    if duration > MAX_DURATION:
        fail("A booking can be at most 3 hours long. Ask for a shorter time, "
             "or split it into separate bookings.")
    return day, start, end


def conflicts(room_name, day, start, end):
    """Bookings in the room that overlap [start, end). Back-to-back does NOT overlap."""
    out = []
    for b in BOOKINGS.values():
        if b["room"].lower() != room_name.lower() or b["date"] != day.isoformat():
            continue
        b_start, b_end = parse_time(b["start"], "x"), parse_time(b["end"], "x")
        if start < b_end and b_start < end:
            out.append(b)
    return out


def norm_features(features):
    wanted = []
    for f in features or []:
        key = re.sub(r"[\s-]+", "_", str(f).strip().lower())
        if key not in KNOWN_FEATURES:
            fail(f"Unknown feature '{f}'. Known features: {', '.join(KNOWN_FEATURES)}.")
        wanted.append(key)
    return wanted


def public_booking(b):
    return {"booking_id": b["id"], "room": b["room"], "employee_id": b["employee_id"],
            "date": b["date"], "start_time": b["start"], "end_time": b["end"],
            "attendees": b["attendees"], "title": b["title"]}


# -------------------------------------------------------------------------- tools
@mcp.tool()
def list_rooms(min_capacity: int | None = None, features: list[str] | None = None) -> dict:
    """List meeting rooms. Optionally filter by minimum capacity and required features.
    Known features: video_call, projector, whiteboard. Use this to answer questions like
    'which rooms hold 6 people with a video call?'. This does NOT check availability."""
    wanted = norm_features(features)
    rooms = [r for r in ROOMS.values()
             if (min_capacity is None or r["capacity"] >= min_capacity)
             and all(f in r["features"] for f in wanted)]
    rooms.sort(key=lambda r: r["capacity"])
    return {"count": len(rooms), "rooms": rooms}


@mcp.tool()
def check_availability(room: str, date: str, start_time: str, end_time: str,
                       attendees: int | None = None) -> dict:
    """Check whether ONE room is free for a time slot. Always call this before book_room.
    date = YYYY-MM-DD, times = 24-hour HH:MM. Pass attendees to also check capacity.
    Returns available true/false (a busy room is a normal answer, not an error)."""
    r = get_room(room)
    day, start, end = validate_slot(date, start_time, end_time)
    result = {"room": r["name"], "date": day.isoformat(),
              "start_time": fmt(start), "end_time": fmt(end), "capacity": r["capacity"]}
    if attendees is not None and attendees > r["capacity"]:
        return {**result, "available": False, "reason":
                f"{r['name']} holds {r['capacity']} people but {attendees} are coming. "
                f"Try find_available_rooms for a bigger room."}
    clashes = conflicts(r["name"], day, start, end)
    if clashes:
        busy = ", ".join(f"{b['start']}–{b['end']}" for b in clashes)
        return {**result, "available": False, "reason":
                f"{r['name']} is busy {busy}. Try find_available_rooms for another room."}
    return {**result, "available": True}


@mcp.tool()
def find_available_rooms(date: str, start_time: str, end_time: str, attendees: int,
                         features: list[str] | None = None) -> dict:
    """Find ALL rooms that are free for the slot AND big enough for the attendees
    (smallest suitable room first). Use it to suggest alternatives when a room is
    busy or too small. date = YYYY-MM-DD, times = 24-hour HH:MM."""
    if attendees < 1:
        fail("Number of attendees must be at least 1.")
    day, start, end = validate_slot(date, start_time, end_time)
    wanted = norm_features(features)
    free = [r for r in ROOMS.values()
            if r["capacity"] >= attendees
            and all(f in r["features"] for f in wanted)
            and not conflicts(r["name"], day, start, end)]
    free.sort(key=lambda r: r["capacity"])
    out = {"date": day.isoformat(), "start_time": fmt(start), "end_time": fmt(end),
           "attendees": attendees, "count": len(free), "rooms": free}
    if not free:
        out["note"] = "No room is free for that slot. Suggest a different time."
    return out


@mcp.tool()
def book_room(employee_id: str, room: str, date: str, start_time: str, end_time: str,
              attendees: int, title: str) -> dict:
    """Book a room. Only call after check_availability said available=true and you have
    the employee ID, date, times and attendee count from the employee (never guess them).
    date = YYYY-MM-DD, times = 24-hour HH:MM. Returns the booking_id."""
    global _next_id
    emp = get_employee(employee_id)
    r = get_room(room)
    day, start, end = validate_slot(date, start_time, end_time)
    if attendees < 1:
        fail("Number of attendees must be at least 1.")
    if attendees > r["capacity"]:
        fail(f"{r['name']} holds {r['capacity']} people but {attendees} are coming. "
             f"Try find_available_rooms for a bigger room.")
    # Overlap check + insert happen in one synchronous block (no await in between),
    # so two requests can never both pass the check for the same slot.
    clashes = conflicts(r["name"], day, start, end)
    if clashes:
        busy = ", ".join(f"{b['start']}–{b['end']}" for b in clashes)
        fail(f"{r['name']} is busy {busy}. Try find_available_rooms for another room.")
    booking_id = f"BK-{_next_id}"
    _next_id += 1
    booking = {"id": booking_id, "room": r["name"], "employee_id": emp["id"],
               "date": day.isoformat(), "start": fmt(start), "end": fmt(end),
               "attendees": attendees, "title": title.strip() or "Meeting"}
    BOOKINGS[booking_id] = booking
    log(f"BOOKED {booking_id}: {r['name']} {day} {fmt(start)}-{fmt(end)} by {emp['id']}")
    return public_booking(booking)


@mcp.tool()
def cancel_booking(employee_id: str, booking_id: str) -> dict:
    """Cancel a booking. Only the employee who made the booking can cancel it.
    booking_id must come from a tool result (book_room or list_my_bookings)."""
    emp = get_employee(employee_id)
    b = BOOKINGS.get(str(booking_id).strip().upper())
    if not b:
        fail(f"Booking '{booking_id}' was not found. Use list_my_bookings to see your bookings.")
    if b["employee_id"] != emp["id"]:
        fail(f"Booking {b['id']} was made by another employee, so you cannot cancel it. "
             f"Only the person who made a booking can cancel it.")
    del BOOKINGS[b["id"]]
    log(f"CANCELLED {b['id']} by {emp['id']}")
    return {"cancelled": True, **public_booking(b)}


@mcp.tool()
def list_my_bookings(employee_id: str) -> dict:
    """List all upcoming bookings made by one employee (use it to find a booking_id
    when the employee wants to cancel but does not know the ID)."""
    emp = get_employee(employee_id)
    mine = sorted((b for b in BOOKINGS.values() if b["employee_id"] == emp["id"]),
                  key=lambda b: (b["date"], b["start"]))
    return {"employee_id": emp["id"], "count": len(mine),
            "bookings": [public_booking(b) for b in mine]}


if __name__ == "__main__":
    log(f"starting on stdio, TODAY={TODAY}, rooms={len(ROOMS)}, bookings={len(BOOKINGS)}")
    mcp.run(transport="stdio")
