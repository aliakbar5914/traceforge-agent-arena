"""The gate between the model's text and execution.

Layer 1 (parse + schema): is it JSON, and does it fit AgentDecision?
Layer 2 (semantics):      does it make sense against our data and current state?
Nothing is executed unless both layers pass. Retry limits live in the agent loop.
"""
import json
from dataclasses import dataclass, field
from typing import Optional
from pydantic import ValidationError
from app.models import AgentDecision, AgentState, describe_errors
from app.tools import TOOLS, load_data


class DecisionError(Exception):
    """The model output could not be turned into an AgentDecision."""


def parse_decision(raw: str) -> AgentDecision:
    """Layer 1. Tolerates code fences or chatter around the JSON, nothing more."""
    text = raw.strip()
    start = text.find('{')
    if start == -1:
        raise DecisionError('no JSON object found in the output')
    try:
        data, _ = json.JSONDecoder().raw_decode(text[start:])   # reads one object, ignores the rest
    except json.JSONDecodeError as exc:
        raise DecisionError(f'invalid JSON: {exc.msg}') from exc
    try:
        return AgentDecision.model_validate(data)
    except ValidationError as exc:
        raise DecisionError(describe_errors(exc)) from exc


def _check_call(decision: AgentDecision, state: AgentState) -> list[str]:
    action, args = decision.action, decision.arguments
    try:
        TOOLS[action].args_model.model_validate(args)
    except ValidationError as exc:
        return [f'arguments for {action} are invalid: {describe_errors(exc)}']
    problems = []
    data = load_data()
    account, device = args.get('account'), args.get('device')
    if account and account not in {a['account'] for a in data['accounts']}:
        problems.append(f"account '{account}' does not exist. Use an exact id such as first.last taken "
                        "from the ticket; if the ticket does not identify the account, ask for "
                        "clarification instead of guessing")
    if device and device not in {d['device'] for d in data['devices']}:
        problems.append(f"device '{device}' is not a known device")
    if state.has_tried(action, args):
        problems.append(f'{action} was already called with these arguments; choose a different call or finish')
    if action == 'write_sandbox_report':
        if not state.searched():
            problems.append('write_sandbox_report was called before any search; gather evidence first')
        if state.report_written:
            problems.append('the report was already written; complete the triage now')
    return problems


def _check_completion(decision: AgentDecision, state: AgentState) -> list[str]:
    problems = []
    if not state.report_written:
        problems.append('call write_sandbox_report successfully before completing')
    if not decision.triage.evidence:
        problems.append('triage.evidence must list at least one finding, or state that no evidence was found')
    return problems


def check_semantics(decision: AgentDecision, state: AgentState) -> list[str]:
    """Layer 2. Returns a list of problems; an empty list means the decision is acceptable."""
    if decision.status == 'continue':
        return _check_call(decision, state)
    if decision.status == 'completed':
        return _check_completion(decision, state)
    return []


@dataclass
class Verdict:
    decision: Optional[AgentDecision] = None
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.decision is not None and not self.problems

    def repair_note(self) -> str:
        """Short, specific feedback for the model's next attempt."""
        lines = '\n'.join(f'{i}. {p}' for i, p in enumerate(self.problems, 1))
        return ('Your previous output was rejected because:\n' + lines +
                '\nReturn one corrected JSON decision that fixes every point.')


def validate_decision(raw: str, state: AgentState) -> Verdict:
    try:
        decision = parse_decision(raw)
    except DecisionError as exc:
        return Verdict(problems=[str(exc)])
    return Verdict(decision=decision, problems=check_semantics(decision, state))
