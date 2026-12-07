"""Tests the Think -> Act -> Observe loop, the MAX_STEPS cap and the MCP->Gemini tool
conversion with a scripted fake Gemini client (no API key needed).
Run:  python tests/test_agent_loop.py"""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from agent import MAX_STEPS, BookingAgent, to_gemini_tools  # noqa: E402
from mcp_client import MCPClient  # noqa: E402


def call(name, **args):
    return NS(candidates=[NS(content=types.Content(
        role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]))])


def say(t):
    return NS(candidates=[NS(content=types.Content(role="model", parts=[types.Part(text=t)]))])


class FakeGemini:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0
        self.aio = NS(models=NS(generate_content=self.generate_content))

    async def generate_content(self, **kw):
        self.calls += 1
        return self.replies.pop(0) if self.replies else call("list_rooms")


async def main():
    slot = dict(date="2027-01-11", start_time="10:00", end_time="11:00")
    async with MCPClient(env={"TODAY": "2027-01-04"}) as mcp:
        # 1. every MCP tool converts to a Gemini function declaration (no anyOf/title/default left)
        decls = to_gemini_tools(await mcp.list_claude_tools())[0].function_declarations
        assert len(decls) == 6
        assert "anyOf" not in json.dumps([d.parameters_json_schema for d in decls])
        lr = next(d for d in decls if d.name == "list_rooms").parameters_json_schema
        assert lr["properties"]["min_capacity"]["type"] == "integer", lr
        print(f"PASS  {len(decls)} MCP tools converted to Gemini function declarations")

        # 2. happy path: check -> book -> answer
        llm = FakeGemini([call("check_availability", room="Everest", **slot, attendees=3),
                          call("book_room", employee_id="E101", room="Everest", **slot,
                               attendees=3, title="design review"),
                          say("Booked Everest.")])
        answer = await BookingAgent(mcp, llm=llm).run("I'm E101. Book Everest ...")
        assert answer == "Booked Everest." and llm.calls == 3, (answer, llm.calls)
        print("PASS  loop: check -> book -> final answer in 3 steps")

        # 3. a rejection is fed back as an error result
        hist = []
        llm = FakeGemini([call("book_room", employee_id="E102", room="Everest", date="2027-01-11",
                               start_time="15:00", end_time="16:00", attendees=8, title="x"),
                          say("Everest is too small.")])
        await BookingAgent(mcp, llm=llm, verbose=False).run("book", hist)
        resp = hist[2].parts[0].function_response.response
        assert "error" in resp and "holds 6" in resp["error"], resp
        print("PASS  server isError is passed back to Gemini as an 'error' result")

        # 4. step cap
        llm = FakeGemini([])
        answer = await BookingAgent(mcp, llm=llm, verbose=False).run("loop forever")
        assert llm.calls == MAX_STEPS == 8, llm.calls
        print(f"PASS  loop stops after MAX_STEPS={MAX_STEPS} model calls")


asyncio.run(main())
