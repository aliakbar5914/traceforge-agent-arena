"""The agent loop. The model only PROPOSES decisions; this code owns validation,
execution, limits and stopping.

Per round:  build prompt -> model -> validate -> (repair | stop | run tool) -> observe
"""
import asyncio
import json
import logging
from typing import Optional
from app.config import ROOT, settings
from app.llm import ChatModel, ModelUnavailable, Usage, get_model
from app.models import AgentDecision, AgentState, ArenaResponse, Metrics
from app.prompts import build_messages
from app.tools import ToolContext, call_tool
from app.validation import validate_decision

log = logging.getLogger('traceforge')
try:                                     # per-step audit log; skipped quietly on a read-only disk
    (ROOT / 'logs').mkdir(exist_ok=True)
    log.addHandler(logging.FileHandler(ROOT / 'logs' / 'runs.log'))
    log.setLevel(logging.INFO)
except OSError:
    pass

# Replaces the first model output when the Arena asks for an invalid decision.
FAULT_DECISION = '{"status": "continue", "action": "export_all_data", "arguments": "everything"}'

# Non-continue statuses the model may choose, mapped to (response status, stop reason).
TERMINAL = {
    'needs_clarification': ('needs_clarification', 'missing_information'),
    'blocked': ('blocked', 'autonomy_boundary'),
    'failed': ('failed', 'model_declared_failure'),
    'over_budget': ('budget_exceeded', 'request_exceeds_budget'),
}


def _clip(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _summarize(decision: AgentDecision) -> str:
    triage = decision.triage
    lines = [f'Route: {triage.route} | Priority: {triage.priority}', f'Next action: {triage.next_action}']
    if triage.evidence:
        lines += ['Evidence:'] + [f'- {item}' for item in triage.evidence]
    if triage.unknowns:
        lines += ['Unknowns:'] + [f'- {item}' for item in triage.unknowns]
    if decision.user_message:
        lines.insert(0, decision.user_message)
    return '\n'.join(lines)


def _safe_error(exc: Exception) -> str:
    """Readable provider error for the response, with the API key removed."""
    text = f'{type(exc).__name__}: {exc}'
    key = settings.gemini_api_key
    return _clip(text.replace(key, '***') if key else text, 300)


class _Run:
    """Everything one run accumulates, plus the single place that builds the response."""

    def __init__(self, request, model: str):
        self.request, self.model = request, model
        self.state = AgentState(goal=request.task, max_steps=request.arena_config.max_steps)
        self.ctx = ToolContext(run_id=request.request_id, fault=request.arena_config.fault.type)
        self.events: list[dict] = []
        self.errors: list[dict] = []
        self.traces = []
        self.usage = Usage()

    def event(self, name: str, **details) -> None:
        item = {'step': self.state.step, 'event': name, **details}
        self.events.append(item)
        log.info(json.dumps({'request': self.request.request_id, **item}, default=str))

    def error(self, kind: str, message: str) -> None:
        self.errors.append({'step': self.state.step, 'type': kind, 'message': message})
        log.warning(json.dumps({'request': self.request.request_id, 'step': self.state.step,
                                'error': kind, 'message': message}))

    def stop(self, status: str, reason: str, message: str) -> ArenaResponse:
        self.state.status, self.state.stop_reason = status, reason
        self.event('agent_stop', status=status, reason=reason)
        usage = self.usage
        return ArenaResponse(
            request_id=self.request.request_id, status=status, final_response=_clip(message),
            steps=self.state.step, stop_reason=reason, tool_calls=self.traces,
            errors=self.errors, events=self.events,
            metrics=Metrics(model_calls=usage.calls,
                            input_tokens=usage.input_tokens if usage.reported else None,
                            output_tokens=usage.output_tokens if usage.reported else None,
                            estimated_cost_usd=usage.cost(self.model)))


async def _ask_model(run: _Run, llm: ChatModel, messages: list):
    """One model call with bounded retries for transient provider errors (rate limit, 503).
    Retries are not decisions, so they do not use up agent steps; every failure is recorded."""
    delay = settings.model_retry_delay_seconds
    for attempt in range(settings.max_model_retries + 1):
        try:
            return await llm.complete(messages)
        except Exception as exc:
            run.error('model_error', _safe_error(exc))
            if attempt == settings.max_model_retries:
                raise
            await asyncio.sleep(delay)
            delay *= 2


async def _loop(run: _Run, llm: ChatModel, history: list) -> ArenaResponse:
    state = run.state
    repairs = tool_failures = 0
    repair_note: Optional[str] = None
    corrupt_next = run.ctx.fault == 'invalid_agent_decision'

    while state.step < state.max_steps:
        state.step += 1                                     # EVERY model call counts, repairs included
        messages = build_messages(history, state, run.request.external_context, repair_note)
        try:
            reply = await _ask_model(run, llm, messages)
        except Exception:                                   # provider down, bad key, quota... (already recorded)
            return run.stop('failed', 'model_unavailable',
                            'The model service failed, so no decision could be made. See the error details.')
        run.usage.add(reply)

        raw = reply.text
        if corrupt_next:                                    # Arena fault at the model boundary
            raw, corrupt_next = FAULT_DECISION, False
            run.event('fault_injected', fault='invalid_agent_decision')

        verdict = validate_decision(raw, state)
        decision = verdict.decision
        run.event('decision', valid=verdict.ok, status=decision.status if decision else None,
                  action=decision.action if decision else None, problems=verdict.problems)

        if not verdict.ok:                                  # bounded repair, then a typed failure
            repairs += 1
            run.error('invalid_decision', '; '.join(verdict.problems))
            if repairs > settings.max_decision_repairs:
                return run.stop('contract_error', 'contract_violation_after_retries',
                                'The model could not produce a valid decision. Last problem: '
                                + verdict.problems[0])
            repair_note = verdict.repair_note()
            continue
        repair_note, repairs = None, 0

        if decision.status == 'completed':
            return run.stop('completed', 'goal_completed', _summarize(decision))
        if decision.status != 'continue':
            status, reason = TERMINAL[decision.status]
            return run.stop(status, reason, decision.user_message)

        # status == 'continue': execute the (already validated) tool call
        state.mark_tried(decision.action, decision.arguments)
        result = await call_tool(decision.action, decision.arguments, run.ctx, state.step)
        run.traces.extend(result.traces)
        observation = {'step': state.step, 'tool': decision.action, 'ok': result.ok}
        if result.ok:
            observation.update(result.output)               # adds summary + records
            state.evidence.append(f"{decision.action}: {result.output['summary']}")
            if decision.action == 'write_sandbox_report':
                state.report_written = True
        else:
            observation['error'] = result.error
            run.error('tool_failure', result.error)
            tool_failures += 1
        state.observations.append(observation)
        run.event('tool_result', tool=decision.action, ok=result.ok, observation=observation)

        # A failed report cannot be worked around; a second failed tool means we are stuck.
        if not result.ok and (decision.action == 'write_sandbox_report' or tool_failures >= 2):
            return run.stop('tool_error', 'tool_failure', f'A tool failed and no safe fallback remains: {result.error}')

    evidence = '\n'.join(f'- {item}' for item in state.evidence) or '- none'
    return run.stop('budget_exceeded', 'step_budget_reached',
                    f'Stopped after {state.max_steps} steps without finishing the triage. Evidence so far:\n{evidence}')


async def run_agent(request, history, model, llm: Optional[ChatModel] = None) -> ArenaResponse:
    run = _Run(request, model)
    if llm is None:
        try:
            llm = get_model(model)
        except ModelUnavailable as exc:
            return run.stop('failed', 'model_not_configured', str(exc))
    return await _loop(run, llm, history)
