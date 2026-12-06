"""Run the Painter-Critic system: python main.py [--subject "..."]"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv

warnings.filterwarnings("ignore", message=r".*LoopAgent is deprecated.*")

from google.adk.agents.run_config import RunConfig  # noqa: E402
from google.adk.events import Event  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from painter_critic.agents import MAX_ROUNDS, build_root_agent  # noqa: E402

DEFAULT_SUBJECT = (
    "A white lighthouse with red stripes on a rocky cliff by the sea at sunset. "
    "Its lamp glows and casts a beam of light across the sky. The low sun is "
    "reflected in the water, and a small sailboat sails in the distance."
)


class ConversationLog:
    """Writes every event of the run to the terminal and to a Markdown file."""

    def __init__(self, path: Path) -> None:
        self._file = path.open("w", encoding="utf-8")
        self.rounds = 0
        self.stopped_by_critic = False

    def write(self, text: str) -> None:
        print(text, flush=True)
        self._file.write(text + "\n")
        self._file.flush()

    def add(self, event: Event) -> None:
        number = event.actions.state_delta.get("round")
        if number and number != self.rounds:
            self.rounds = number
            self.write(f"\n## Round {number}\n")
        if event.error_message:
            self.write(f"**{event.author} ERROR:** {event.error_message}\n")
        for part in (event.content.parts if event.content else None) or []:
            if part.text and part.text.strip() and not part.thought:
                self.write(f"**{event.author.upper()}:**\n\n{part.text.strip()}\n")
            elif part.function_call:
                args = json.dumps(part.function_call.args)
                self.write(f"- {event.author} calls `{part.function_call.name}({args})`")
            elif part.function_response:
                result = part.function_response.response
                if result != {"status": "ok"}:
                    self.write(f"  - `{part.function_response.name}` returned `{json.dumps(result)}`")
        if event.author == "critic" and event.actions.escalate:
            self.stopped_by_critic = True


async def run(subject: str, output_dir: Path, max_rounds: int) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob("round_*.png"):  # do not mix two runs
        old.unlink()

    log = ConversationLog(output_dir / "conversation_log.md")
    log.write(f"# Painter-Critic conversation\n\n**Subject:** {subject}")

    runner = InMemoryRunner(
        agent=build_root_agent(subject, output_dir, max_rounds),
        app_name="painter_critic",
    )
    session = await runner.session_service.create_session(
        app_name="painter_critic", user_id="user"
    )
    # The runner is called once. The LoopAgent runs all rounds inside this
    # single invocation; this loop only reads the resulting event stream.
    async for event in runner.run_async(
        user_id="user",
        session_id=session.id,
        new_message=types.UserContent(f"Please draw this: {subject}"),
        run_config=RunConfig(max_llm_calls=1000),
    ):
        log.add(event)

    reason = (
        "the Critic called exit_loop"
        if log.stopped_by_critic
        else f"the maximum of {max_rounds} rounds was reached"
    )
    log.write(f"\n---\n\nFinished after {log.rounds} round(s): {reason}.")
    await runner.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", default=DEFAULT_SUBJECT, help="what to draw")
    parser.add_argument("--output", type=Path, default=Path("new_run"), help="output folder")
    parser.add_argument(
        "--max-rounds", type=int, default=MAX_ROUNDS,
        choices=range(1, MAX_ROUNDS + 1), metavar=f"1-{MAX_ROUNDS}",
    )
    args = parser.parse_args()

    load_dotenv(Path(__file__).with_name(".env"))
    if not os.environ.get("LEHMUS_API_KEY"):
        sys.exit("LEHMUS_API_KEY is not set. Copy .env.example to .env and add your key.")
    asyncio.run(run(args.subject, args.output, args.max_rounds))


if __name__ == "__main__":
    main()
