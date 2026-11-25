# genesis-forecaster

A hobby bot for Metaculus's bot tournaments (FutureEval and MiniBench).

For each new question, Claude Sonnet 5.5 searches the web once and writes dated notes, then Claude
Opus 5.5 makes three forecasts from those notes, each starting from a different angle: outside view,
inside view, and arguing against the obvious answer. The median is submitted with its reasoning. No
person sees or changes a forecast. Reading questions, combining and submitting use Metaculus's
[forecasting-tools](https://github.com/Metaculus/forecasting-tools).

## Rules it keeps

- A probability is never below 1% or above 99%.
- An answer that can't be used is dropped, not repaired by guessing. With fewer than two usable
  forecasts of three, or no research, nothing is submitted for that question.
- Claude gets web search and page reading for research, and no tools for forecasting. The Metaculus
  key is never passed to it.
- `tournament` submits only with `PUBLISH=true`.

## Use

    uv sync
    uv run pytest
    uv run python main.py check        # key accepted? how many open questions?
    uv run python main.py rehearse     # forecast one question, submit nothing
    uv run python main.py test         # submit to Metaculus's bot testing area
    uv run python tools/rehearse.py 3  # no key needed: compare with a public crowd
    uv run python tools/rehearse.py score

On a PC the key is read from `~/.metaculus.env` (`METACULUS_TOKEN=...`) and Claude uses your own
sign-in. In GitHub Actions, add the secrets `METACULUS_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` (from
`claude setup-token`), then the variables `BOT_ENABLED=true` and `PUBLISH=true`. Both are off until then.

It uses the owner's Claude plan limits: about $0.26 a question at API prices in a four-question
rehearsal. `RESEARCH_MODEL` and `FORECAST_MODEL` change the models, `MAX_QUESTIONS` (6) caps a run.
