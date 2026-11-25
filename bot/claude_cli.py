"""One question to Claude Code, one JSON answer.

Runs the Claude Code program (``claude -p``) signed in with the owner's plan: on
the owner's PC through their own sign-in, or in GitHub Actions through
CLAUDE_CODE_OAUTH_TOKEN (``claude setup-token``). It gets a short list of
environment variables, an empty folder, no settings, no MCP servers, and either
no tools or only web search and web reading. The Metaculus key is never passed
on, so nothing on a web page can reach it.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

ENV_KEEP = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE",
            "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "LANG",
            "CLAUDE_CODE_OAUTH_TOKEN")
WEB_TOOLS = "WebSearch,WebFetch"


class ClaudeError(RuntimeError):
    """No usable answer; nothing is made up in its place."""


@dataclass(frozen=True)
class Answer:
    data: dict
    cost_usd: float        # at API prices, for pacing; a plan is not billed per call


def _version(text: str) -> tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(x) for x in m.groups()) if m else ()


def find_program(home: Path | None = None) -> str:
    configured = os.environ.get("CLAUDE_PROGRAM")
    if configured:
        return configured
    if os.name == "nt":
        found = list(((home or Path.home()) / ".vscode" / "extensions").glob(
            "anthropic.claude-code-*/resources/native-binary/claude.exe"))
        if found:
            return str(max(found, key=lambda p: _version(p.parents[2].name)))
    which = shutil.which("claude")
    if which and (os.name != "nt" or which.lower().endswith(".exe")):
        return which
    raise ClaudeError("the Claude Code program was not found")


def clean_env(source: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if source is None else source
    return {k: v for k, v in src.items() if k.upper() in ENV_KEEP}


async def _run(args: list[str], stdin: str, timeout: float, cwd: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, cwd=cwd, env=clean_env())
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin.encode("utf-8")), timeout)
    except (TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out.decode("utf-8", "replace")


async def ask(*, system: str, prompt: str, schema: dict, web: bool = False, model: str | None = None,
              effort: str = "medium", timeout: float = 600, max_usd: float = 1.5, run=_run) -> Answer:
    args = [find_program(), "-p", "--model", model or os.environ.get("FORECAST_MODEL") or "claude-opus-5-5",
            "--effort", effort, "--tools", WEB_TOOLS if web else "", "--strict-mcp-config",
            "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
            "--max-budget-usd", f"{max_usd:.2f}", "--output-format", "json",
            "--system-prompt", system, "--json-schema", json.dumps(schema, separators=(",", ":"))]
    if web:
        args += ["--allowedTools", WEB_TOOLS]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        try:
            code, out = await run(args, prompt, timeout, cwd)
        except TimeoutError as exc:
            raise ClaudeError(f"no answer within {timeout:.0f} s") from exc
        except OSError as exc:
            raise ClaudeError(f"could not start Claude Code: {type(exc).__name__}") from exc
    try:
        body = json.loads(out)
    except ValueError as exc:
        raise ClaudeError(f"no readable answer (exit code {code})") from exc
    data = body.get("structured_output") if isinstance(body, dict) else None
    if code or not isinstance(body, dict) or body.get("is_error") or not isinstance(data, dict):
        why = body.get("result") or body.get("subtype") if isinstance(body, dict) else None
        raise ClaudeError(str(why or "no structured answer")[:300])
    return Answer(data, float(body.get("total_cost_usd") or 0))
