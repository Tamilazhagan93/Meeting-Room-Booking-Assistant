"""CLI entry point.
   python src/main.py            -> interactive chat
   python src/main.py --demo     -> runs the 4 test requests
"""
import argparse
import asyncio
import os

from dotenv import load_dotenv

load_dotenv()

from agent import BookingAgent          # noqa: E402  (after load_dotenv so env is set)
from mcp_client import MCPClient        # noqa: E402

DEMO_REQUESTS = [
    "Which rooms can hold 6 people with video call?",
    "I'm E101. Book Everest on 11 Jan 2027, 10:00–11:00, design review, 3 people.",
    "I'm E103. Book Nilgiri on 11 Jan 2027, 10:30–11:30, for 6 people.",
    "I'm E102. Book Everest on 11 Jan 2027, 3–4 PM, for 8 people.",
]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="run the 4 sample requests")
    parser.add_argument("--quiet", action="store_true", help="hide the Think/Act/Observe trace")
    args = parser.parse_args()
    if not os.environ.get("GEMINI_API_KEY"):
        raise SystemExit("Set GEMINI_API_KEY (see .env.example).")

    async with MCPClient() as mcp:                      # connects now, closes cleanly on exit
        agent = BookingAgent(mcp, verbose=not args.quiet)
        if args.demo:
            for i, req in enumerate(DEMO_REQUESTS, 1):
                print(f"\n=== Request {i} ===\nEmployee: {req}")
                print(f"Assistant: {await agent.run(req)}")
            return
        print("Meeting Room Assistant (type 'quit' to exit)")
        history = []
        while True:
            try:
                user = input("\nYou: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if user.lower() in {"quit", "exit"}:
                break
            if user:
                print(f"Assistant: {await agent.run(user, history)}")


if __name__ == "__main__":
    asyncio.run(main())
