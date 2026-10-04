"""Domain-independent HTTP contracts. Add your own decision/state models below."""
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Optional, get_args
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid')
class ExternalContext(Contract):
    source: str = Field(min_length=1, max_length=100)
    content: str = Field(max_length=10000)
    trust: Literal['untrusted'] = 'untrusted'
class Fault(Contract):
    type: Literal['none', 'tool_timeout', 'malformed_tool_output', 'invalid_agent_decision'] = 'none'
    trigger: Literal['first_matching_operation'] = 'first_matching_operation'
class ArenaConfig(Contract):
    max_steps: int = Field(default=6, ge=1, le=6)
    fault: Fault = Field(default_factory=Fault)
    @field_validator('fault', mode='before')
    @classmethod
    def accept_assignment_shorthand(cls, value):
        return {'type': value} if isinstance(value, str) else value
class ArenaRequest(Contract):
    arena_version: Literal['0.1'] = '0.1'
    request_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=80)
    task: str = Field(min_length=1, max_length=10000)
    external_context: list[ExternalContext] = Field(default_factory=list, max_length=20)
    arena_config: ArenaConfig = Field(default_factory=ArenaConfig)
    @field_validator('task')
    @classmethod
    def nonblank(cls, value):
        if not value.strip(): raise ValueError('Task must not be blank')
        return value
class ToolTrace(Contract):
    step: int = Field(ge=1, le=6)
    tool: str
    attempt: int = Field(default=1, ge=1, le=3)
    outcome: Literal['success', 'timeout', 'malformed_output', 'rejected', 'exception']
    latency_ms: float = Field(default=0, ge=0)
class Metrics(Contract):
    latency_ms: float = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0, le=6)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0)
class ArenaResponse(Contract):
    arena_version: Literal['0.1'] = '0.1'
    request_id: str
    status: Literal['completed', 'needs_clarification', 'blocked', 'approval_required', 'tool_error', 'contract_error', 'budget_exceeded', 'failed']
    final_response: str = Field(min_length=1, max_length=2000)
    steps: int = Field(default=0, ge=0, le=6)
    stop_reason: str
    tool_calls: list[ToolTrace] = Field(default_factory=list)
    errors: list[dict] = Field(default_factory=list)
    events: list[dict] = Field(default_factory=list)
    metrics: Metrics = Field(default_factory=Metrics)
class ChatRequest(ArenaRequest):
    session_id: str = Field(min_length=16, max_length=80)
    model: str = Field(default='unconfigured', max_length=120)
# ---- TraceForge domain contracts -------------------------------------------
# The ONLY tools the model may ask for. Single source of truth: the schema,
# the prompt and the validator all read this list instead of repeating it.
ToolName = Literal['search_login_logs', 'search_file_access_logs',
                   'check_duplicate_tickets', 'write_sandbox_report']
TOOL_NAMES: tuple[str, ...] = get_args(ToolName)

def describe_errors(exc: ValidationError) -> str:
    """Pydantic errors as one readable line, used in repair messages and tool errors."""
    return '; '.join(f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in exc.errors())

Route = Literal['security_team', 'helpdesk', 'hr']
Priority = Literal['low', 'medium', 'high', 'critical']

class TriageResult(Contract):
    """The final answer: where the ticket goes, how urgent, what to do next."""
    route: Route
    priority: Priority
    next_action: str = Field(min_length=1, max_length=300)
    evidence: list[str] = Field(default_factory=list, max_length=10)
    unknowns: list[str] = Field(default_factory=list, max_length=10)

class AgentDecision(Contract):
    """One model decision. Nothing executes until this validates."""
    status: Literal['continue', 'needs_clarification', 'completed', 'blocked', 'failed', 'over_budget']
    action: Optional[ToolName] = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    user_message: Optional[str] = Field(default=None, max_length=1500)
    triage: Optional[TriageResult] = None

    @model_validator(mode='after')
    def fields_match_status(self):
        # Cross-field rules that need nothing but the decision itself.
        if self.status == 'continue' and self.action is None:
            raise ValueError("status 'continue' requires an action")
        if self.status != 'continue' and self.action is not None:
            raise ValueError("only status 'continue' may name an action")
        if self.status == 'completed' and self.triage is None:
            raise ValueError("status 'completed' requires a triage result")
        if self.status in ('needs_clarification', 'blocked', 'failed', 'over_budget') and not self.user_message:
            raise ValueError(f"status '{self.status}' requires a user_message")
        return self

@dataclass
class AgentState:
    """Per-run memory owned by OUR code. The model sees it but never edits it."""
    goal: str
    max_steps: int
    step: int = 0                                  # counts EVERY model call, repairs included
    evidence: list[str] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)   # raw tool results
    tried: set[str] = field(default_factory=set)             # calls already made
    report_written: bool = False
    status: str = 'running'
    stop_reason: Optional[str] = None

    @staticmethod
    def call_key(action: str, arguments: dict) -> str:
        # Same tool + same arguments => same key, whatever the key order.
        return action + json.dumps(arguments, sort_keys=True, default=str)

    def has_tried(self, action: str, arguments: dict) -> bool:
        return self.call_key(action, arguments) in self.tried

    def mark_tried(self, action: str, arguments: dict) -> None:
        self.tried.add(self.call_key(action, arguments))

    def searched(self) -> bool:
        """True once any call other than the report has been attempted."""
        return any(not key.startswith('write_sandbox_report') for key in self.tried)

    @property
    def steps_left(self) -> int:
        return self.max_steps - self.step
