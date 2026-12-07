"""Run the bot.

    python main.py check        is the Metaculus key accepted? how many questions are open?
    python main.py rehearse     forecast one open tournament question; submits nothing
    python main.py test         submit to Metaculus's own bot testing area
    python main.py tournament   forecast new questions in the bot tournament and MiniBench

``tournament`` submits only with PUBLISH=true. The key is METACULUS_TOKEN, from the
environment or, on the owner's PC, from ~/.metaculus.env.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

KEYFILE = Path.home() / ".metaculus.env"


def load_key(path: Path = KEYFILE) -> bool:
    """METACULUS_TOKEN into this process; never printed, never passed to Claude."""
    if not os.environ.get("METACULUS_TOKEN") and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "METACULUS_TOKEN" and value.strip():
                os.environ["METACULUS_TOKEN"] = value.strip().strip('"')
    return bool(os.environ.get("METACULUS_TOKEN"))


def wanted(questions: list, limit: int) -> list:
    """Questions not forecast yet, the soonest to close first."""
    new = [q for q in questions if not getattr(q, "already_forecasted", False)]
    return sorted(new, key=lambda q: str(getattr(q, "close_time", None) or "9999"))[:limit]


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) == 2 else ""
    if mode not in ("check", "rehearse", "test", "tournament"):
        print(__doc__, file=sys.stderr)
        return 2
    if not load_key():
        print(f"no METACULUS_TOKEN in the environment or {KEYFILE}", file=sys.stderr)
        return 1
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    from forecasting_tools import MetaculusClient

    from bot.forecaster import GenesisForecaster

    client = MetaculusClient()
    areas = (["bot-testing-area"] if mode == "test" else
             [client.CURRENT_AI_COMPETITION_ID, client.CURRENT_MINIBENCH_ID])
    questions: list = []
    failed = 0
    for area in areas:
        try:
            found = client.get_all_open_questions_from_tournament(area)
        except Exception as exc:  # noqa: BLE001 - one area failing must not stop the other
            failed += 1
            print(f"{area}: could not be read ({type(exc).__name__})")
            continue
        print(f"{area}: {len(found)} open, {len(wanted(found, 10_000))} not forecast yet")
        questions += found
    if mode == "check":
        return 1 if failed else 0

    publish = mode == "test" or (mode == "tournament" and os.environ.get("PUBLISH", "").lower() == "true")
    limit = 1 if mode == "rehearse" else int(os.environ.get("MAX_QUESTIONS", "6"))
    todo = questions[:limit] if mode == "test" else wanted(questions, limit)
    if not todo:
        print("nothing new to forecast")
        return 1 if failed else 0
    bot = GenesisForecaster(publish_reports_to_metaculus=publish, metaculus_client=client)
    reports = asyncio.run(bot.forecast_questions(todo, return_exceptions=True))
    for q, r in zip(todo, reports):
        if isinstance(r, BaseException):
            failed += 1
            print(f"FAILED {q.page_url}: {type(r).__name__}: {str(r)[:300]}")
        else:
            print(f"{'submitted' if publish else 'not submitted'} {q.page_url}: {r.prediction}")
    print(f"used ${bot.cost_usd:.2f} of the plan's limits, at API prices")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
