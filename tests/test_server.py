"""Deterministic tests of the MCP server through the real MCP client (no LLM needed).
Run:  python tests/test_server.py
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mcp_client import MCPClient  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


async def main():
    async with MCPClient(env={"TODAY": "2027-01-04"}) as c:
        tools = await c.list_claude_tools()
        check("server exposes the room tools",
              {"list_rooms", "check_availability", "find_available_rooms",
               "book_room", "cancel_booking"} <= {t["name"] for t in tools})
        check("tool definitions have name, description, input_schema",
              all({"name", "description", "input_schema"} <= t.keys() for t in tools))

        print("\nThe 4 sample requests")
        r = await c.call_tool("list_rooms", {"min_capacity": 6, "features": ["video call"]})
        names = [x["name"] for x in json.loads(r.text)["rooms"]]
        check("1. rooms for 6 with video call", names == ["Everest", "Nilgiri", "Kanchenjunga"], names)

        slot = {"date": "2027-01-11", "start_time": "10:00", "end_time": "11:00"}
        r = await c.call_tool("check_availability", {"room": "Everest", **slot, "attendees": 3})
        check("2. Everest free before booking", json.loads(r.text)["available"] is True)
        r = await c.call_tool("book_room", {"employee_id": "E101", "room": "Everest", **slot,
                                            "attendees": 3, "title": "design review"})
        b = json.loads(r.text)
        check("2. Everest booked, ID returned", not r.is_error and b["booking_id"].startswith("BK-"), r.text)
        everest_id = b["booking_id"]

        r = await c.call_tool("book_room", {"employee_id": "E103", "room": "Nilgiri",
                                            "date": "2027-01-11", "start_time": "10:30",
                                            "end_time": "11:30", "attendees": 6, "title": "x"})
        check("3. Nilgiri overlap rejected (isError)", r.is_error and "busy 10:00–11:00" in r.text, r.text)
        print("       ->", r.text)
        r = await c.call_tool("find_available_rooms", {"date": "2027-01-11", "start_time": "10:30",
                                                       "end_time": "11:30", "attendees": 6})
        alt = [x["name"] for x in json.loads(r.text)["rooms"]]
        check("3. alternative found (Kanchenjunga)", "Kanchenjunga" in alt and "Nilgiri" not in alt, alt)

        r = await c.call_tool("book_room", {"employee_id": "E102", "room": "Everest",
                                            "date": "2027-01-11", "start_time": "15:00",
                                            "end_time": "16:00", "attendees": 8, "title": "x"})
        check("4. Everest too small rejected (isError)", r.is_error and "holds 6" in r.text, r.text)
        print("       ->", r.text)
        r = await c.call_tool("find_available_rooms", {"date": "2027-01-11", "start_time": "15:00",
                                                       "end_time": "16:00", "attendees": 8})
        alt = [x["name"] for x in json.loads(r.text)["rooms"]]
        check("4. alternative found (Nilgiri, not busy Kanchenjunga)", alt == ["Nilgiri"], alt)

        print("\nOther rules")

        async def book(**kw):
            base = {"employee_id": "E101", "room": "Annapurna", "date": "2027-01-13",
                    "start_time": "10:00", "end_time": "11:00", "attendees": 2, "title": "t"}
            return await c.call_tool("book_room", {**base, **kw})

        r = await book(date="2027-01-09")
        check("weekend rejected", r.is_error and "Saturday" in r.text, r.text)
        r = await book(start_time="08:30", end_time="09:30")
        check("before 09:00 rejected", r.is_error and "09:00" in r.text, r.text)
        r = await book(start_time="18:30", end_time="19:30")
        check("after 19:00 rejected", r.is_error, r.text)
        r = await book(start_time="10:15", end_time="11:00")
        check("non 30-minute step rejected", r.is_error and "30-minute" in r.text, r.text)
        r = await book(start_time="10:00", end_time="10:00")
        check("zero length rejected", r.is_error, r.text)
        r = await book(start_time="10:00", end_time="13:30")
        check("over 3 hours rejected", r.is_error and "3 hours" in r.text, r.text)
        r = await book(start_time="10:00", end_time="13:00")
        check("exactly 3 hours allowed", not r.is_error, r.text)
        r = await book(date="2027-01-04")
        check("not in the future rejected", r.is_error and "future" in r.text, r.text)
        r = await book(date="2027-02-04")
        check("31 days ahead rejected", r.is_error and "too far" in r.text, r.text)
        r = await book(date="2027-02-03", start_time="09:00", end_time="09:30")
        check("30 days ahead allowed", not r.is_error, r.text)
        r = await book(employee_id="E999")
        check("unknown employee rejected", r.is_error and "E999" in r.text, r.text)
        r = await book(room="Mars")
        check("unknown room rejected", r.is_error and "Mars" in r.text, r.text)

        r = await c.call_tool("book_room", {"employee_id": "E104", "room": "Nilgiri",
                                            "date": "2027-01-11", "start_time": "11:00",
                                            "end_time": "12:00", "attendees": 4, "title": "b2b"})
        check("back-to-back (10-11 then 11-12) allowed", not r.is_error, r.text)

        print("\nCancellation")
        r = await c.call_tool("cancel_booking", {"employee_id": "E102", "booking_id": everest_id})
        check("non-owner cannot cancel (isError)", r.is_error and "another employee" in r.text, r.text)
        r = await c.call_tool("cancel_booking", {"employee_id": "E101", "booking_id": "BK-9999"})
        check("unknown booking ID rejected", r.is_error, r.text)
        r = await c.call_tool("cancel_booking", {"employee_id": "E101", "booking_id": everest_id})
        check("owner can cancel", not r.is_error, r.text)
        r = await c.call_tool("check_availability", {"room": "Everest", **slot})
        check("slot is free again after cancel", json.loads(r.text)["available"] is True, r.text)

    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


asyncio.run(main())
