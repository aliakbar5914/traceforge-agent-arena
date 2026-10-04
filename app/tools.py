"""The four sandbox tools and the single gateway every tool call goes through.

Tools only READ data/sample_data.json or WRITE one file inside the sandbox
folder. Nothing here can touch a real system.
"""
import asyncio
import json
import re
import os
from dataclasses import dataclass, field
from datetime import datetime, time, timezone
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Optional
from pydantic import Field, ValidationError, field_validator, model_validator
from app.config import ROOT, settings
from app.models import TOOL_NAMES, Contract, Priority, Route, ToolTrace, describe_errors

DATA_PATH = ROOT / 'data' / 'sample_data.json'
SANDBOX_ROOT = Path(os.getenv('TRACEFORGE_SANDBOX_ROOT', str(ROOT / 'sandbox')))


class ToolRejected(Exception):
    """The request itself is wrong (bad account...). Retrying cannot help."""


# ---- Typed inputs: one model per tool ---------------------------------------
class LoginSearchArgs(Contract):
    account: str = Field(min_length=1, max_length=100)
    start: Optional[str] = None      # ISO date or datetime, inclusive
    end: Optional[str] = None

    @field_validator('start', 'end')
    @classmethod
    def must_be_iso(cls, value):
        if value is not None:
            datetime.fromisoformat(value)   # raises ValueError -> validation error
        return value

    @model_validator(mode='after')
    def start_not_after_end(self):
        if self.start and self.end and _parse(self.start) > _parse(self.end, end_of_day=True):
            raise ValueError('start must not be after end')
        return self


class FileSearchArgs(Contract):
    account: Optional[str] = Field(default=None, max_length=100)
    device: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode='after')
    def need_one_filter(self):
        if not self.account and not self.device:
            raise ValueError('give an account or a device')
        return self


class DuplicateArgs(Contract):
    account: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=3, max_length=300)


class ReportArgs(Contract):
    route: Route
    priority: Priority
    action: str = Field(min_length=1, max_length=300)
    timeline: list[str] = Field(default_factory=list, max_length=20)
    evidence: list[str] = Field(default_factory=list, max_length=10)
    unknowns: list[str] = Field(default_factory=list, max_length=10)


# ---- Typed output: every tool must return this shape ------------------------
class ToolOutput(Contract):
    summary: str
    records: list[dict]


# ---- Helpers ----------------------------------------------------------------
@lru_cache(maxsize=1)
def load_data() -> dict:
    return json.loads(DATA_PATH.read_text())


def _parse(text: str, end_of_day: bool = False) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is not None:            # the log data has no timezone, so compare on one clock
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    if end_of_day and len(text) == 10:       # "2026-10-01" means the whole day
        return datetime.combine(moment.date(), time.max)
    return moment


def _require_account(account: str) -> None:
    if account not in {a['account'] for a in load_data()['accounts']}:
        raise ToolRejected(f"unknown account '{account}'")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r'[a-z0-9]+', text.lower()) if len(w) > 3}


@dataclass
class ToolContext:
    """Per-run settings the gateway needs."""
    run_id: str
    fault: str = 'none'
    fault_used: bool = False
    sandbox_root: Path = SANDBOX_ROOT

    @property
    def sandbox_dir(self) -> Path:
        # run_id comes from the caller, so strip anything that could escape the folder.
        return self.sandbox_root / re.sub(r'[^A-Za-z0-9_-]', '_', self.run_id)[:64]


# ---- The tools --------------------------------------------------------------
def search_login_logs(args: LoginSearchArgs, ctx: ToolContext) -> dict:
    _require_account(args.account)
    start = _parse(args.start) if args.start else None
    end = _parse(args.end, end_of_day=True) if args.end else None
    records = [dict(r) for r in load_data()['login_logs']
               if r['account'] == args.account
               and (start is None or _parse(r['time']) >= start)
               and (end is None or _parse(r['time']) <= end)]
    return {'summary': f"{len(records)} login record(s) for {args.account}", 'records': records}


def search_file_access_logs(args: FileSearchArgs, ctx: ToolContext) -> dict:
    if args.account:
        _require_account(args.account)
    records = [dict(r) for r in load_data()['file_access_logs']
               if (not args.account or r['account'] == args.account)
               and (not args.device or r['device'] == args.device)]
    who = args.account or args.device
    return {'summary': f"{len(records)} file record(s) for {who}", 'records': records}


def check_duplicate_tickets(args: DuplicateArgs, ctx: ToolContext) -> dict:
    _require_account(args.account)
    mine = _words(args.summary)
    matches = []
    for ticket in load_data()['existing_tickets']:
        if ticket['account'] != args.account:
            continue
        theirs = _words(ticket['summary'])
        # Overlap coefficient: shared words / size of the SHORTER text.
        score = len(mine & theirs) / max(1, min(len(mine), len(theirs)))
        if score >= 0.4:
            matches.append({**ticket, 'similarity': round(score, 2)})
    return {'summary': f"{len(matches)} similar ticket(s) for {args.account}", 'records': matches}


def write_sandbox_report(args: ReportArgs, ctx: ToolContext) -> dict:
    ctx.sandbox_dir.mkdir(parents=True, exist_ok=True)
    (ctx.sandbox_dir / 'report.json').write_text(json.dumps(args.model_dump(), indent=2))
    return {'summary': 'Sandbox report saved',
            'records': [{'path': f'sandbox/{ctx.sandbox_dir.name}/report.json'}]}


@dataclass(frozen=True)
class ToolSpec:
    args_model: type[Contract]
    fn: Callable[[Any, ToolContext], dict]


TOOLS: dict[str, ToolSpec] = {
    'search_login_logs': ToolSpec(LoginSearchArgs, search_login_logs),
    'search_file_access_logs': ToolSpec(FileSearchArgs, search_file_access_logs),
    'check_duplicate_tickets': ToolSpec(DuplicateArgs, check_duplicate_tickets),
    'write_sandbox_report': ToolSpec(ReportArgs, write_sandbox_report),
}
assert set(TOOLS) == set(TOOL_NAMES), 'TOOLS and ToolName are out of sync'


# ---- The gateway ------------------------------------------------------------
@dataclass
class ToolResult:
    ok: bool
    output: Optional[dict] = None
    error: Optional[str] = None
    traces: list[ToolTrace] = field(default_factory=list)


def _take_fault(ctx: ToolContext) -> str:
    """The Arena fault hits the FIRST real tool execution only, then is spent."""
    if ctx.fault in ('tool_timeout', 'malformed_tool_output') and not ctx.fault_used:
        ctx.fault_used = True
        return ctx.fault
    return 'none'


async def _invoke(spec: ToolSpec, args: Contract, ctx: ToolContext) -> Any:
    fault = _take_fault(ctx)
    if fault == 'tool_timeout':
        await asyncio.sleep(3600)            # hang; the caller's wait_for cancels it
    raw = await asyncio.to_thread(spec.fn, args, ctx)
    return 'corrupted-output' if fault == 'malformed_tool_output' else raw


async def call_tool(name: str, raw_args: dict, ctx: ToolContext, step: int, *,
                    retries: Optional[int] = None, timeout: Optional[float] = None) -> ToolResult:
    """Run one tool safely. Never raises; always returns a typed ToolResult."""
    retries = settings.max_tool_retries if retries is None else retries
    timeout = settings.tool_timeout_seconds if timeout is None else timeout
    result = ToolResult(ok=False)

    def record(attempt: int, outcome: str, started: float) -> None:
        result.traces.append(ToolTrace(step=step, tool=name, attempt=attempt, outcome=outcome,
                                       latency_ms=(perf_counter() - started) * 1000))

    spec = TOOLS.get(name)
    if spec is None:
        result.error = f"unknown tool '{name}'"
        record(1, 'rejected', perf_counter())
        return result
    try:
        args = spec.args_model.model_validate(raw_args)
    except ValidationError as exc:
        result.error = describe_errors(exc)
        record(1, 'rejected', perf_counter())
        return result

    for attempt in range(1, retries + 2):            # first try + `retries` retries
        started = perf_counter()
        try:
            raw = await asyncio.wait_for(_invoke(spec, args, ctx), timeout)
            result.output = ToolOutput.model_validate(raw).model_dump()
            result.ok, result.error, outcome = True, None, 'success'
        except ToolRejected as exc:
            result.error, outcome = str(exc), 'rejected'
        except TimeoutError:
            result.error, outcome = f'{name} timed out after {timeout}s', 'timeout'
        except ValidationError:
            result.error, outcome = f'{name} returned malformed output', 'malformed_output'
        except Exception as exc:                      # a tool bug must not crash the run
            result.error, outcome = f'{name} failed: {type(exc).__name__}', 'exception'
        record(attempt, outcome, started)
        if result.ok or outcome == 'rejected':       # retrying a rejection cannot help
            break
    return result
