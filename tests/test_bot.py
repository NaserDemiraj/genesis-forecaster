from __future__ import annotations

import datetime as dt
import json
from unittest.mock import MagicMock

import pytest
from forecasting_tools import BinaryQuestion, DateQuestion, MultipleChoiceQuestion, NumericQuestion

import main
from bot import claude_cli, prompts, values
from bot.claude_cli import Answer, ClaudeError
from bot.forecaster import GenesisForecaster

UTC = dt.timezone.utc
P = values.PERCENTILES


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------
def test_a_probability_is_a_percentage_and_never_certain():
    assert values.probability(37.5) == 0.375
    assert values.probability(0) == 0.01 and values.probability(100) == 0.99


@pytest.mark.parametrize("bad", [None, "50", True, float("nan"), float("inf"), -1, 101])
def test_an_unusable_probability_is_refused(bad):
    with pytest.raises(values.BadForecast):
        values.probability(bad)


def rows(**kw):
    return [{"option": k, "percent": v} for k, v in kw.items()]


def test_options_keep_their_order_sum_to_one_and_are_never_zero():
    got = values.options(rows(b=0, a=70, c=30), ["a", "b", "c"])
    assert [n for n, _ in got] == ["a", "b", "c"]
    assert sum(p for _, p in got) == pytest.approx(1)
    assert 0.005 < got[1][1] < 0.02 and got[0][1] > got[2][1]


@pytest.mark.parametrize("bad", [None, [], rows(a=100), rows(a=50, b=20), rows(a=50, b=50, z=0),
                                 rows(a=120, b=-20), rows(a="x", b=50), [{"option": "a", "percent": 50}] * 2])
def test_unusable_options_are_refused(bad):
    with pytest.raises(values.BadForecast):
        values.options(bad, ["a", "b"])


def pct(*v):
    return {f"p{p}": x for p, x in zip(P, v)}


def test_percentiles_rise_and_ties_are_only_nudged():
    got = values.increasing(pct(1, 1, 2, 3, 4, 5, 6, 6), 0, 10)
    vs = [v for _, v in got]
    assert all(b > a for a, b in zip(vs, vs[1:])) and vs[1] == pytest.approx(1, abs=1e-4)
    assert [p for p, _ in got] == [0.05, 0.1, 0.2, 0.4, 0.6, 0.8, 0.9, 0.95]


@pytest.mark.parametrize("bad", [{}, pct(1, 2, 3, 4, 5, 6, 7, "8"), pct(8, 7, 6, 5, 4, 3, 2, 1)])
def test_unusable_percentiles_are_refused(bad):
    with pytest.raises(values.BadForecast):
        values.increasing(bad, 0, 10)


def test_dates_become_utc_seconds():
    got = values.timestamps({f"p{p}": f"2026-12-{i + 1:02d}" for i, p in enumerate(P)})
    assert got["p5"] == dt.datetime(2026, 12, 1, tzinfo=UTC).timestamp()
    assert values.timestamps({f"p{p}": "2026-12-01T10:00:00Z" for p in P})["p95"] == \
        dt.datetime(2026, 12, 1, 10, tzinfo=UTC).timestamp()
    with pytest.raises(values.BadForecast):
        values.timestamps({f"p{p}": "soon" for p in P})


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------
def program(monkeypatch, reply, code=0):
    monkeypatch.setenv("CLAUDE_PROGRAM", "claude-test")
    seen = {}

    async def run(args, stdin, timeout, cwd):
        seen.update(args=args, stdin=stdin)
        if isinstance(reply, Exception):
            raise reply
        return code, reply if isinstance(reply, str) else json.dumps(reply)
    return run, seen


async def call(run, **kw):
    return await claude_cli.ask(system="s", prompt="p", schema={"type": "object"}, run=run, **kw)


async def test_claude_gets_no_tools_or_only_the_web(monkeypatch):
    run, seen = program(monkeypatch, {"structured_output": {"a": 1}, "total_cost_usd": 0.2})
    assert await call(run) == Answer({"a": 1}, 0.2)
    a = seen["args"]
    assert a[a.index("--tools") + 1] == "" and "--allowedTools" not in a and seen["stdin"] == "p"
    await call(run, web=True)
    a = seen["args"]
    assert a[a.index("--tools") + 1] == a[a.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert a[a.index("--setting-sources") + 1] == "" and "--strict-mcp-config" in a
    assert not any("skip-permissions" in x for x in a)


def test_the_metaculus_key_never_reaches_claude(monkeypatch):
    env = claude_cli.clean_env({"PATH": "p", "METACULUS_TOKEN": "secret", "ANTHROPIC_API_KEY": "k",
                                "CLAUDE_CODE_OAUTH_TOKEN": "t"})
    assert env == {"PATH": "p", "CLAUDE_CODE_OAUTH_TOKEN": "t"}


@pytest.mark.parametrize("reply, code", [("x", 0), ("[]", 0), ({"structured_output": None}, 0),
                                         ({"is_error": True, "structured_output": {"a": 1}}, 0),
                                         ({"structured_output": {"a": 1}}, 1), (TimeoutError(), 0),
                                         (OSError("gone"), 0)])
async def test_anything_but_a_clean_answer_is_an_error(monkeypatch, reply, code):
    run, _ = program(monkeypatch, reply, code)
    with pytest.raises(ClaudeError):
        await call(run)


# ---------------------------------------------------------------------------
# The bot
# ---------------------------------------------------------------------------
REPORT = "As of 2026-11-20 the figure stood at 41, up from 40 in October, per the official release. " * 2


class Claude:
    """Answers each forecast in turn; research always works unless told otherwise."""

    def __init__(self, *answers, report=REPORT):
        self.answers, self.report, self.calls = list(answers), report, []

    async def __call__(self, **kw):
        self.calls.append(kw)
        if kw.get("web"):
            return Answer({"report": self.report, "sources": ["https://a.example"]}, 0.1)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return Answer({"reasoning": "because"} | a, 0.05)


def bot(claude):
    return GenesisForecaster(ask=claude, metaculus_client=MagicMock())


BASE = dict(question_text="Will it happen?", page_url="https://m.example/1", resolution_criteria="Per X.",
            close_time=dt.datetime(2026, 12, 1, tzinfo=UTC))


async def run_one(claude, question):
    b = bot(claude)
    report = (await b.forecast_questions([question], return_exceptions=True))[0]
    return b, report


async def test_a_binary_question_gets_the_median_of_three_angles():
    c = Claude(*[{"probability_percent": p} for p in (20, 90, 30)])
    b, r = await run_one(c, BinaryQuestion(**BASE))
    assert r.prediction == 0.30
    assert [k.get("web", False) for k in c.calls] == [True, False, False, False]
    assert [k.get("model") for k in c.calls] == ["claude-sonnet-5-5", None, None, None]
    assert len({k["prompt"].rsplit("\n\n", 1)[1] for k in c.calls[1:]}) == 3       # three lenses
    assert all("Per X." in k["prompt"] and REPORT[:40] in k["prompt"] for k in c.calls[1:])
    assert b.cost_usd == pytest.approx(0.25) and "because" in r.explanation


async def test_one_bad_answer_is_dropped_two_fail_the_question():
    _, r = await run_one(Claude({"probability_percent": 20}, ClaudeError("busy"), {"probability_percent": 40}),
                         BinaryQuestion(**BASE))
    assert r.prediction == pytest.approx(0.30)
    _, r = await run_one(Claude({"probability_percent": 20}, ClaudeError("busy"), {"probability_percent": 400}),
                         BinaryQuestion(**BASE))
    assert isinstance(r, BaseException)


async def test_without_research_there_is_no_forecast():
    c = Claude({"probability_percent": 20}, report="nothing")
    _, r = await run_one(c, BinaryQuestion(**BASE))
    assert isinstance(r, BaseException) and len(c.calls) == 1


async def test_multiple_choice():
    q = MultipleChoiceQuestion(**BASE, options=["Red", "Blue", "Other"])
    _, r = await run_one(Claude(*[{"options": rows(Red=a, Blue=90 - a, Other=10)} for a in (50, 60, 70)]), q)
    got = {o.option_name: o.probability for o in r.prediction.predicted_options}
    assert got["Red"] == pytest.approx(0.6, abs=0.03) and sum(got.values()) == pytest.approx(1)


@pytest.mark.parametrize("open_lower, open_upper", [(False, False), (True, True), (False, True)])
async def test_numeric(open_lower, open_upper):
    q = NumericQuestion(**BASE, lower_bound=0, upper_bound=100, open_lower_bound=open_lower,
                        open_upper_bound=open_upper, zero_point=None, unit_of_measure="points")
    answers = [{"percentiles": pct(*[x + s for x in (20, 25, 30, 38, 44, 52, 60, 66)])} for s in (0, 2, 4)]
    c = Claude(*answers)
    _, r = await run_one(c, q)
    cdf = r.prediction.get_cdf()
    assert len(cdf) == 201 and all(b.percentile >= a.percentile for a, b in zip(cdf, cdf[1:]))
    middle = next(x.value for x in cdf if x.percentile >= 0.5)
    assert 40 < middle < 48
    assert "points" in c.calls[1]["prompt"]


async def test_date():
    q = DateQuestion(**BASE, lower_bound=dt.datetime(2026, 12, 1, tzinfo=UTC),
                     upper_bound=dt.datetime(2027, 12, 1, tzinfo=UTC), open_lower_bound=False,
                     open_upper_bound=True, zero_point=None)
    dates = ["2026-12-20", "2027-01-05", "2027-02-01", "2027-03-15", "2027-05-01", "2027-07-01", "2027-09-01", "2027-10-15"]
    _, r = await run_one(Claude(*[{"percentiles": pct(*dates)}] * 3), q)
    cdf = r.prediction.get_cdf()
    middle = dt.datetime.fromtimestamp(next(x.value for x in cdf if x.percentile >= 0.5), UTC)
    assert dt.datetime(2027, 3, 1, tzinfo=UTC) < middle < dt.datetime(2027, 5, 1, tzinfo=UTC)


async def test_it_submits_only_when_told_to():
    q = BinaryQuestion(**BASE, id_of_post=1, id_of_question=2)
    client = MagicMock()
    b = GenesisForecaster(ask=Claude(*[{"probability_percent": 30}] * 3), metaculus_client=client)
    await b.forecast_questions([q])
    client.post_binary_question_prediction.assert_not_called()
    b = GenesisForecaster(ask=Claude(*[{"probability_percent": 30}] * 3), metaculus_client=client,
                          publish_reports_to_metaculus=True)
    await b.forecast_questions([q])
    client.post_binary_question_prediction.assert_called_once()
    client.post_question_comment.assert_called_once()          # a comment is required for prizes


def test_the_schemas_name_every_field_they_need():
    assert set(prompts.NUMERIC_SCHEMA["properties"]["percentiles"]["required"]) == {f"p{p}" for p in P}
    assert prompts.choice_schema(["x"])["properties"]["options"]["items"]["properties"]["option"]["enum"] == ["x"]


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------
def test_the_key_is_read_from_its_file_and_the_environment_wins(tmp_path, monkeypatch):
    monkeypatch.delenv("METACULUS_TOKEN", raising=False)
    f = tmp_path / "k.env"
    f.write_text("﻿METACULUS_TOKEN = abc \r\n", encoding="utf-8")
    assert main.load_key(f) and main.os.environ["METACULUS_TOKEN"] == "abc"
    monkeypatch.setenv("METACULUS_TOKEN", "from-env")
    main.load_key(f)
    assert main.os.environ["METACULUS_TOKEN"] == "from-env"
    monkeypatch.delenv("METACULUS_TOKEN")
    assert main.load_key(tmp_path / "none") is False


def test_new_questions_only_soonest_first():
    q = lambda n, day, done=False: MagicMock(n=n, already_forecasted=done,  # noqa: E731
                                             close_time=dt.datetime(2026, 12, day, tzinfo=UTC))
    assert [x.n for x in main.wanted([q("c", 9), q("done", 1, True), q("a", 2), q("b", 3)], 2)] == ["a", "b"]


def test_an_unknown_command_does_nothing(capsys):
    assert main.main(["main.py"]) == 2 and main.main(["main.py", "go"]) == 2
