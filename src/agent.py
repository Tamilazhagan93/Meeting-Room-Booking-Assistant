"""Gemini agent loop: Think -> Act -> Observe, at most MAX_STEPS model calls.

Only this file knows about Gemini. The MCP server and MCP client are unchanged."""
import os

from google import genai
from google.genai import types

MAX_STEPS = 8
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")


def build_system_prompt():
    today = os.environ.get("TODAY", "2027-01-04")
    return f"""You are a meeting room booking assistant for employees. Today's date is {today}.
You can only act through your tools. The booking server enforces all rules; you help the
employee use it correctly.

Behaviour rules:
1. CHECK BEFORE BOOKING: always call check_availability for the exact room and slot before
   calling book_room.
2. SUGGEST ALTERNATIVES: if the room is busy or too small, call find_available_rooms and
   suggest a free room that fits. Do not book the alternative until the employee agrees.
3. ASK, DON'T GUESS: if the employee ID, date, start/end time, or number of attendees is
   missing, ask for it. Never make up or assume these values. (Meeting title may default
   to "Meeting" if not given.)
4. NEVER INVENT IDs: booking IDs and room names come only from tool results.
5. CONFIRM CLEARLY: after a successful booking state the room, date, start-end time and
   the booking ID.
6. EXPLAIN REJECTIONS: if a tool returns an error, explain the reason in simple words and
   say what the employee can do next.

Formatting for tools: dates as YYYY-MM-DD, times as 24-hour HH:MM (3 PM = 15:00).
Convert dates like "11 Jan 2027" to 2027-01-11. Keep answers short and friendly."""


def _simplify(schema):
    """MCP/pydantic JSON Schema -> a simple schema Gemini accepts.
    Optional params arrive as anyOf[{type:X},{type:null}] with 'title'/'default'; collapse them."""
    if isinstance(schema, list):
        return [_simplify(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    s = dict(schema)
    any_of = s.pop("anyOf", None)
    if any_of:
        non_null = [x for x in any_of if x.get("type") != "null"]
        if len(non_null) == 1:
            s = {**_simplify(non_null[0]), **s}
    for key in ("title", "default", "additionalProperties", "$defs"):
        s.pop(key, None)
    for key in ("properties",):
        if key in s:
            s[key] = {k: _simplify(v) for k, v in s[key].items()}
    if "items" in s:
        s["items"] = _simplify(s["items"])
    return s


def to_gemini_tools(claude_style_tools):
    """The MCP client returns {name, description, input_schema}; wrap them for Gemini."""
    decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                       parameters_json_schema=_simplify(t["input_schema"]))
             for t in claude_style_tools]
    return [types.Tool(function_declarations=decls)]


class BookingAgent:
    def __init__(self, mcp_client, llm=None, model=MODEL, max_steps=MAX_STEPS, verbose=True):
        self.mcp = mcp_client
        self.llm = llm or genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))
        self.model = model
        self.max_steps = max_steps
        self.verbose = verbose
        self.config = None

    async def run(self, user_text, history=None, on_event=None):
        """Process one employee message. `history` (list of Content) is mutated so chats continue.
        `on_event(step, kind, text)` is called for every THINK / ACT / OBSERVE / DONE (used by the UI)."""

        def trace(step, kind, text=""):
            if self.verbose:
                print(f"   [step {step}] {kind:<7} {text}")
            if on_event:
                on_event(step, kind, text)

        if self.config is None:
            tools = to_gemini_tools(await self.mcp.list_claude_tools())   # every tool from the MCP client
            self.config = types.GenerateContentConfig(
                system_instruction=build_system_prompt(),
                tools=tools,
                # we run the loop ourselves, so turn off the SDK's automatic tool calling
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            )
        contents = history if history is not None else []
        contents.append(types.Content(role="user", parts=[types.Part(text=user_text)]))

        for step in range(1, self.max_steps + 1):
            # THINK: Gemini decides what to do next
            resp = await self.llm.aio.models.generate_content(
                model=self.model, contents=contents, config=self.config)
            model_content = resp.candidates[0].content
            contents.append(model_content)      # keep the full turn (incl. thought signatures)

            parts = model_content.parts or []
            text = "".join(p.text for p in parts if p.text and not p.thought).strip()
            calls = [p.function_call for p in parts if p.function_call]
            if not calls:
                trace(step, "DONE")
                return text

            if text:
                trace(step, "THINK", text)

            # ACT + OBSERVE: run each tool via MCP, feed results back to Gemini
            result_parts = []
            for call in calls:
                args = dict(call.args or {})
                trace(step, "ACT", f"{call.name}({args})")
                out = await self.mcp.call_tool(call.name, args)
                flag = "ERROR " if out.is_error else ""
                trace(step, "OBSERVE", f"{flag}{' '.join(out.text.split())[:300]}")
                payload = {"error": out.text} if out.is_error else {"output": out.text}
                result_parts.append(types.Part.from_function_response(name=call.name, response=payload))
            contents.append(types.Content(role="user", parts=result_parts))

        msg = ("Sorry, I couldn't finish that request in the allowed number of steps. "
               "Please try again with the details in one message.")
        contents.append(types.Content(role="model", parts=[types.Part(text=msg)]))
        return msg
