"""The bot: one web research pass per question, then three forecasts whose median is submitted.

Reading questions, combining forecasts and submitting are done by Metaculus's own
forecasting-tools library; only research and forecasting are replaced.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os

from forecasting_tools import (
    BinaryQuestion,
    ConditionalPrediction,
    ConditionalQuestion,
    DateQuestion,
    ForecastBot,
    MetaculusQuestion,
    MultipleChoiceQuestion,
    NumericDistribution,
    NumericQuestion,
    Percentile,
    PredictedOptionList,
    ReasonedPrediction,
)

from bot import prompts, values
from bot.claude_cli import Answer, ClaudeError, ask

log = logging.getLogger("genesis-forecaster")


def _today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def research_model() -> str:
    # Reading the web is most of the cost; the forecasts themselves are cheap and use the stronger model.
    return os.environ.get("RESEARCH_MODEL") or "claude-sonnet-5-5"


class GenesisForecaster(ForecastBot):
    #: One question at a time: the owner's plan limits are shared with their own work.
    _one_at_a_time = asyncio.Semaphore(1)

    def __init__(self, *args, ask=ask, **kwargs) -> None:
        self._ask = ask
        self.cost_usd = 0.0
        self._lens = 0
        kwargs.setdefault("research_reports_per_question", 1)
        kwargs.setdefault("predictions_per_research_report", len(prompts.LENSES))
        # A single surviving forecast is not a median; better none than a lone guess.
        kwargs.setdefault("required_successful_predictions", 0.6)
        super().__init__(*args, enable_summarize_research=False, **kwargs)

    @classmethod
    def _llm_config_defaults(cls):
        return {}                    # every model call goes through Claude Code below

    async def _claude(self, **kwargs) -> dict:
        answer: Answer = await self._ask(**kwargs)
        self.cost_usd += answer.cost_usd
        return answer.data

    async def run_research(self, question: MetaculusQuestion) -> str:
        async with self._one_at_a_time:
            data = await self._claude(system=prompts.RESEARCH_SYSTEM, web=True, model=research_model(),
                                      schema=prompts.RESEARCH_SCHEMA,
                                      prompt=prompts.question_text(question, _today()))
        report = str(data.get("report") or "").strip()
        if len(report) < 80:
            raise ClaudeError("the research came back empty")
        sources = [s for s in data.get("sources") or [] if isinstance(s, str)][:12]
        return report + ("\n\nSources:\n" + "\n".join(f"- {s}" for s in sources) if sources else "")

    async def _forecast(self, question: MetaculusQuestion, research: str, schema: dict,
                        notes: str = "") -> dict:
        lens = prompts.LENSES[self._lens % len(prompts.LENSES)]
        self._lens += 1
        prompt = "\n\n".join(filter(None, [
            prompts.question_text(question, _today()), notes, f"RESEARCH NOTES:\n{research}", lens]))
        async with self._one_at_a_time:
            data = await self._claude(system=prompts.FORECAST_SYSTEM, prompt=prompt, schema=schema)
        data["reasoning"] = str(data.get("reasoning") or "").strip()[:4000] or "(no reasoning given)"
        return data

    # -- question types ---------------------------------------------------
    async def _run_forecast_on_binary(self, question: BinaryQuestion, research: str):
        data = await self._forecast(question, research, prompts.BINARY_SCHEMA)
        return ReasonedPrediction(prediction_value=values.probability(data.get("probability_percent")),
                                  reasoning=data["reasoning"])

    async def _run_forecast_on_multiple_choice(self, question: MultipleChoiceQuestion, research: str):
        names = list(question.options)
        data = await self._forecast(question, research, prompts.choice_schema(names),
                                    "OPTIONS:\n" + "\n".join(f"- {n}" for n in names))
        chosen = values.options(data.get("options"), names)
        value = PredictedOptionList(predicted_options=[
            {"option_name": n, "probability": p} for n, p in chosen])
        return ReasonedPrediction(prediction_value=value, reasoning=data["reasoning"])

    async def _run_forecast_on_numeric(self, question: NumericQuestion, research: str):
        # Discrete questions state friendlier ("nominal") bounds than the ones they compute with.
        shown_lower = question.lower_bound if question.nominal_lower_bound is None else question.nominal_lower_bound
        shown_upper = question.upper_bound if question.nominal_upper_bound is None else question.nominal_upper_bound
        unit = question.unit_of_measure or ""
        notes = " ".join([
            f"UNITS: {unit or 'not stated; infer them from the question'}.",
            prompts.bounds_text(shown_lower, shown_upper, question.open_lower_bound,
                                question.open_upper_bound, unit), prompts.WIDE])
        data = await self._forecast(question, research, prompts.NUMERIC_SCHEMA, notes)
        pairs = values.increasing(data.get("percentiles") or {}, question.lower_bound, question.upper_bound)
        return self._distribution(question, pairs, data["reasoning"])

    async def _run_forecast_on_date(self, question: DateQuestion, research: str):
        notes = " ".join([
            prompts.bounds_text(question.lower_bound.date(), question.upper_bound.date(),
                                question.open_lower_bound, question.open_upper_bound), prompts.WIDE])
        data = await self._forecast(question, research, prompts.DATE_SCHEMA, notes)
        pairs = values.increasing(values.timestamps(data.get("percentiles") or {}),
                                  question.lower_bound.timestamp(), question.upper_bound.timestamp())
        return self._distribution(question, pairs, data["reasoning"])

    @staticmethod
    def _distribution(question, pairs, reasoning: str):
        value = NumericDistribution.from_question(
            [Percentile(percentile=p, value=v) for p, v in pairs], question)
        value.get_cdf()              # raises here if Metaculus would refuse it
        return ReasonedPrediction(prediction_value=value, reasoning=reasoning)

    async def _run_forecast_on_conditional(self, question: ConditionalQuestion, research: str):
        parts = {}
        for name, sub in (("parent", question.parent), ("child", question.child),
                          ("yes", question.question_yes), ("no", question.question_no)):
            parts[name] = await self._make_prediction(sub, research)
        return ReasonedPrediction(
            reasoning="\n\n".join(f"{n.upper()}: {p.reasoning}" for n, p in parts.items()),
            prediction_value=ConditionalPrediction(
                parent=parts["parent"].prediction_value, child=parts["child"].prediction_value,
                prediction_yes=parts["yes"].prediction_value, prediction_no=parts["no"].prediction_value))
