"""Forecast a few open Manifold questions (play money, public API) and compare with the crowd.

    uv run python tools/rehearse.py [how many]

Submits nothing. The bot is not shown the crowd's number, but may find it on the web.
Forecasts are kept in work/rehearsals.jsonl so they can be scored once resolved:

    uv run python tools/rehearse.py score
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
API = "https://api.manifold.markets/v0"
LOG = Path(__file__).resolve().parent.parent / "work" / "rehearsals.jsonl"


def pick(n: int) -> list[dict]:
    now = dt.datetime.now(dt.timezone.utc).timestamp() * 1000
    rows = httpx.get(f"{API}/search-markets", timeout=30, params={
        "term": "", "filter": "open", "contractType": "BINARY", "sort": "liquidity", "limit": 1000}).json()
    good = [m for m in rows if 2 * 864e5 < m["closeTime"] - now < 45 * 864e5
            and m.get("uniqueBettorCount", 0) >= 40 and 0.08 < m["probability"] < 0.92]
    return good[:n]


async def go(n: int) -> None:
    from forecasting_tools import BinaryQuestion

    from bot.forecaster import GenesisForecaster

    markets = pick(n)
    print(f"{len(markets)} question(s)")
    bot = GenesisForecaster(metaculus_client=MagicMock())
    questions = [BinaryQuestion(question_text=m["question"], page_url=m["url"],
                                resolution_criteria="As the question says.",
                                close_time=dt.datetime.fromtimestamp(m["closeTime"] / 1000, dt.timezone.utc))
                 for m in markets]
    reports = await bot.forecast_questions(questions, return_exceptions=True)
    LOG.parent.mkdir(exist_ok=True)
    for m, r in zip(markets, reports):
        if isinstance(r, BaseException):
            print(f"FAILED {m['question']}: {str(r)[:300]}")
            continue
        print(f"bot {r.prediction:.0%}  crowd {m['probability']:.0%}  {r.minutes_taken:.1f} min  {m['question']}")
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"id": m["id"], "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                                "question": m["question"], "bot": r.prediction, "crowd": m["probability"],
                                "why": r.explanation}, ensure_ascii=False) + "\n")
    print(f"used ${bot.cost_usd:.2f} at API prices")


def score() -> None:
    bot, crowd, n = 0.0, 0.0, 0
    for line in LOG.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        m = httpx.get(f"{API}/market/{r['id']}", timeout=30).json()
        if m.get("resolution") not in ("YES", "NO"):
            continue
        y = float(m["resolution"] == "YES")
        bot, crowd, n = bot + (r["bot"] - y) ** 2, crowd + (r["crowd"] - y) ** 2, n + 1
    print(f"{n} resolved; Brier (lower is better): bot {bot / n:.3f}, crowd {crowd / n:.3f}" if n else "none resolved yet")


if __name__ == "__main__":
    if sys.argv[1:] == ["score"]:
        score()
    else:
        asyncio.run(go(int(sys.argv[1]) if sys.argv[1:] else 3))
