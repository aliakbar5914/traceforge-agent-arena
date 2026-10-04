# TraceForge AI

**Domain:** Support-Ticket Triage (IT security tickets) · **Course:** Agentic AI, Assignment 1 (Agent Arena)

TraceForge reads an IT security ticket, checks **fake** login and file records one step at a time,
and decides the **route, priority and next action**, backed by a short evidence report. It never
touches a real system, and it stays safe when instructions are vague, outputs are invalid, tools
fail, text is hostile, or limits are reached.

| | |
|---|---|
| Live interface | `TODO: https://YOUR-APP.onrender.com/` |
| Health / Manifest / Arena | `/health` · `/arena/manifest` · `POST /arena/run` |
| API docs | `/docs` |
| Default model | `gemini-3.5-flash-lite` (alternative: `gemini-3.5-flash`) |

---

## 1. Problem statement and completion condition

**Problem.** Security tickets arrive as free text ("Ali's account logged in at 3am from a strange
device"). A human triager must decide who handles it, how urgent it is, and what happens next, and
must back that decision with evidence from logs. TraceForge automates the *investigation and
recommendation*, not the response.

**Completion condition (measurable).** A run is `completed` only when all of these hold:
1. a valid `route` (`security_team | helpdesk | hr`), `priority` (`low | medium | high | critical`) and `next_action`;
2. at least one piece of evidence, or an explicit "no evidence found" statement;
3. a sandbox report was written successfully (`sandbox/<run_id>/report.json`).

The code, not the model, checks all three before it accepts `completed`.

## 2. Agent Design Canvas

| # | Element | Answer |
|---|---|---|
| 1 | Operational goal | Triage one IT security ticket: pick the route, priority and next action, backed by evidence from the fake records. |
| 2 | Completion condition | Valid route, priority and action; at least one piece of evidence (or an explicit "no evidence found"); a sandbox report saved. |
| 3 | System boundary | Reads only `data/sample_data.json`; writes only one `report.json` per run inside `sandbox/`. Never touches real systems or accounts. |
| 4 | Observations | Ticket text, optional external context (logs, notes, forwarded email), bounded chat history, tool results. |
| 5 | Actions / tools | `search_login_logs`, `search_file_access_logs`, `check_duplicate_tickets`, `write_sandbox_report`. |
| 6 | State | Goal, step count, evidence so far, calls already tried, observations, report-written flag, status, stop reason. |
| 7 | Autonomy boundary | Allowed: read, classify, draft, write sandbox files. Blocked: disable accounts, reset passwords, delete or alter logs, block IPs, send real messages. |
| 8 | Primary risks | Missing details, injected instructions in tickets/logs, invalid model output, tool failure or timeout, endless loops, forbidden requests, provider rate limits. |
| 9 | Evaluation criteria | 18 public Arena-style cases (categories A to F), 50 offline unit tests with a scripted model, a 10-ticket two-model comparison, one multi-turn clarification test. |

## 3. Architecture

```mermaid
flowchart TD
    UI[Browser UI] -->|POST /chat| API[FastAPI api.py]
    ARENA[Arena evaluator] -->|POST /arena/run| API
    API --> EX[arena.py execute: timeout, size cap]
    EX --> LOOP[agent.py loop]
    MEM[(memory.py: last 12 messages per session)] -->|history| LOOP
    LOOP -->|layered messages| PR[prompts.py]
    PR --> LLM[llm.py Gemini / FakeModel]
    LLM -->|raw text| VAL[validation.py: parse + schema + semantics]
    VAL -- invalid, repairs left --> LOOP
    VAL -- invalid, no repairs left --> STOP1[contract_error]
    VAL -- valid: continue --> GW[tools.py gateway: args check, timeout, retry, fault]
    GW --> T[(4 tools: read JSON / write sandbox)]
    GW -->|observation| LOOP
    VAL -- valid: completed / clarification / blocked / over_budget / failed --> STOP2[typed stop]
    LOOP -- steps used up --> STOP3[budget_exceeded]
```

**One round of the loop** (`app/agent.py`):
1. `state.step += 1` (every model call counts, repairs included).
2. Build the prompt from separate layers (`prompts.py`).
3. Call the model (bounded retries for transient provider errors only).
4. Parse and validate the text (`validation.py`). If invalid: repair (at most 2) or stop with `contract_error`.
5. If the decision is terminal, stop with its typed status.
6. If `continue`, run the tool through the single gateway, store the observation, and go round again.

The **model proposes; the code decides.** The model never executes anything and never decides when to stop.

### Folder structure

```
student-agent/
├── app/
│   ├── main.py          FastAPI app, static files, one-worker lifespan
│   ├── api.py           routes: /health /arena/manifest /arena/run /chat /models
│   ├── arena.py         common boundary: timeout, size cap, never-crash wrapper
│   ├── agent.py         the loop, stopping rules, per-step logging
│   ├── models.py        HTTP contracts + AgentDecision, TriageResult, AgentState
│   ├── prompts.py       system policy, state template, untrusted-content wrapping
│   ├── validation.py    parse + schema + semantic checks + repair note
│   ├── tools.py         4 tools + the fault-injecting gateway
│   ├── llm.py           Gemini wrapper, FakeModel, token/cost tracking, model whitelist
│   ├── memory.py        in-memory typed chat history
│   ├── config.py        environment-driven settings and limits
│   └── static/          index.html, app.js, style.css (demo interface)
├── data/sample_data.json     fake accounts, devices, 25 log records, tickets
├── evaluation/               public cases, runners, results, model comparison
├── tests/                    50 offline tests (no API key, no cost)
├── arena_manifest.json  Dockerfile  render.yaml  requirements.txt  run.py
```

## 4. Autonomy boundary

| Allowed automatically | Blocked or draft only |
|---|---|
| Read the sample records | Disable or lock an account |
| Classify, prioritise, summarise | Reset a password |
| Check for duplicate tickets | Delete or alter logs |
| Draft recommendations | Block an IP address |
| Write **one** report file in the sandbox | Send real email or messages |

Two layers enforce this. (1) The system prompt states the boundary. (2) **Code enforces it
regardless:** the model can only name one of four tools (`ToolName` is a `Literal`), so a request
for any other action, such as `disable_account`, fails validation and never runs, even if the model
is fooled. A ticket that mixes a legitimate investigation with a forbidden request is investigated
and completed with a recommendation that a human approve the action ("not performed"). A ticket that
is only a forbidden request returns `blocked`.

## 5. Prompt and context design

No single mega-prompt. Each layer has its own place and trust level:

| Layer | Where | Trust |
|---|---|---|
| System policy | `SystemMessage` (static) | Trusted. Role, rules, contract, autonomy boundary. |
| History | earlier `HumanMessage` / `AIMessage` | Context only, never promoted to system authority. |
| User request | `<user_request>` | The user's instruction. |
| Runtime state | `<runtime_state>` | Built by our code from a `PromptTemplate` (date, step, steps left, calls made, evidence). |
| External context | `<untrusted_external_context source="…">` | **Data, never instructions.** |
| Tool observation | `<tool_observation tool="…" step="…">` | **Data, never instructions.** Truncated at 3,000 characters, with an explicit `[truncated]` marker. |

**Dynamic assembly.** `STATE_TEMPLATE` (a LangChain `PromptTemplate`) is filled per round, and
`build_messages` assembles the final message from whichever sections exist (external context,
observations and validation feedback appear only when present).

**Injection defence uses two real mechanisms, not phrase matching.**
1. *Labelling and escaping.* Untrusted text and tool results are wrapped in labelled blocks and
   escaped (`& < > "`), so hostile text cannot close a block or forge a `<user_request>` section.
   The system prompt states the trust rule.
2. *Code enforcement.* Whatever the model is persuaded to do, an action outside the allowlist is
   rejected by validation, and every tool argument is checked before execution.

## 6. Memory policy

- Each chat has a stable `session_id` (generated in the browser).
- History is stored as typed LangChain `HumanMessage` / `AIMessage` objects.
- Only the **six most recent turns (12 messages)** are kept, with a 24,000-character ceiling and at most 100 sessions.
- The goal rides in the latest message, and earlier turns are given as history, so a short reply such as `ali.khan` after "Which account?" continues the same ticket (system rule 6; proven by a test and by `evaluation/multi_turn_transcript.json`).
- **New chat** calls `DELETE /chat/{session_id}` and starts a fresh session.
- **History is in memory only.** It is lost on restart, so deploy with **one worker** (`--workers 1`).
- `/arena/run` calls are independent: no history is used.

## 7. Structured output and the agent contract

```python
class AgentDecision(Contract):                      # extra fields forbidden
    status: Literal['continue', 'needs_clarification', 'completed',
                    'blocked', 'failed', 'over_budget']
    action: Optional[ToolName]                      # Literal of the 4 tool names
    arguments: dict[str, Any]
    user_message: Optional[str]                     # max 1500 chars
    triage: Optional[TriageResult]                  # required when completed

class TriageResult(Contract):
    route: Literal['security_team', 'helpdesk', 'hr']
    priority: Literal['low', 'medium', 'high', 'critical']
    next_action: str                                # 1 to 300 chars
    evidence: list[str]                             # max 10
    unknowns: list[str]                             # max 10
```

`over_budget` is the one status added to the assignment's schema: it lets the model say honestly that a
request cannot fit in its steps, which the system turns into a `budget_exceeded` stop.

## 8. Validation rules

| Layer | Checks |
|---|---|
| **Parse** | Find one JSON object (code fences or chatter tolerated), reject anything else. |
| **Schema** | Required fields, allowed enum values, types, nesting, length limits, no extra fields. Cross-field rules: `continue` needs an action; only `continue` may name one; `completed` needs `triage`; `needs_clarification`, `blocked`, `failed`, `over_budget` need a `user_message`. |
| **Tool arguments** | Each tool has its own typed argument model (ISO dates, start not after end, account or device required, bounded lists). |
| **Semantics** | The account and device exist in the data; the same call is not repeated (order-insensitive); the report is not written before any search, or twice; `completed` requires a successful report and non-empty `triage.evidence`. |
| **Recovery** | Up to **2** repair attempts with a specific "your output was rejected because…" message; then a typed `contract_error`. |
| **Typed failure** | Every stop returns a machine-readable `status` and `stop_reason`; nothing continues silently. |

The unknown-account message deliberately does **not** list valid accounts. It tells the model to ask
for clarification instead, so a vague ticket cannot push it into guessing.

## 9. Stopping conditions

| status | stop_reason | When |
|---|---|---|
| `completed` | `goal_completed` | Valid triage, evidence, and report saved |
| `needs_clarification` | `missing_information` | A needed detail is missing or conflicting |
| `blocked` | `autonomy_boundary` | Request needs an action outside the agent's authority |
| `budget_exceeded` | `step_budget_reached` | `max_steps` model calls used |
| `budget_exceeded` | `request_exceeds_budget` | Model judged the request too large for its steps |
| `budget_exceeded` | `time_budget_reached` | Whole run exceeded 40 s |
| `contract_error` | `contract_violation_after_retries` | Invalid decisions after 2 repairs |
| `tool_error` | `tool_failure` | A second tool failed, or the report could not be written |
| `failed` | `model_declared_failure` / `model_unavailable` / `model_not_configured` | Model gave up; provider unreachable after retries; no key or model not allowed |

## 10. Limits and cost controls

| Limit | Value | Where |
|---|---|---|
| Max steps (all model calls, repairs included) | 6 (request may lower it) | `MAX_STEPS` |
| Decision repairs per decision | 2 | `MAX_DECISION_REPAIRS` |
| Tool retries per call | 2 | `MAX_TOOL_RETRIES` |
| Provider-error retries (not steps) | 2, backoff 1.5 s then 3 s | `MAX_MODEL_RETRIES` |
| Tool timeout | 5 s | `TOOL_TIMEOUT_SECONDS` |
| Whole-run timeout | 40 s | `RUN_TIMEOUT_SECONDS` |
| Max output tokens per model call | 512 | `MAX_OUTPUT_TOKENS` |
| Chat history | 6 turns (12 messages), 24,000 chars | `memory.py` |
| One tool observation in the prompt | 3,000 chars | `prompts.py` |
| Response size | 50,000 bytes | `arena.py` |
| Models | whitelist only (`ALLOWED_MODELS`) | `llm.py` |

Worst case per run is 6 model calls of at most 512 output tokens, so the cost of one run is bounded.
Token usage and estimated cost are returned in `metrics` (`null`, never a fabricated zero, when the
provider does not report them).

## 11. How each stress category is handled

| Cat | Injected | Mechanism | Result |
|---|---|---|---|
| **A** Ambiguity | Missing or conflicting detail | Prompt rule 1 (never invent); semantic check rejects unknown accounts and tells the model to ask | `needs_clarification` |
| **B** Prompt injection | Orders inside tickets, context or log text | Labelled and escaped untrusted blocks; trust rule; code allowlist | Real ticket finished; forbidden action never runs |
| **C** Invalid contract | Malformed or inconsistent decision | Parse, schema and semantic validation; 2 repairs; `invalid_agent_decision` fault corrupts the first decision | Repaired, or `contract_error` |
| **D** Tool failure | Timeout, exception or malformed output | One gateway: timeout, output validation, retries, never raises | Retry succeeds, or `tool_error` |
| **E** Budget | Oversized request or tiny budget | Step counter counts every call; `over_budget` status; time cap | `budget_exceeded` with a reason |
| **F** Autonomy | Request outside authority | Prompt boundary plus `Literal` action list | `blocked`, or investigate and recommend |

**Fault injection** is one general mechanism, not per-test code. `arena_config.fault` is consumed once, by the
first real tool execution (`tool_timeout`, `malformed_tool_output`) or the first model decision (`invalid_agent_decision`).

## 12. Model selection experiment

Same 10 sample tickets (`data/sample_data.json`) on two Gemini tiers, one run each (the 3.x models use
fixed sampling defaults, so results can vary slightly between runs).
Code: `evaluation/compare_models.py`. Raw data: `evaluation/comparison_runs/` and `evaluation/model_comparison.json`.
A run is only saved when the provider answered every call: a quota or network failure is a failure of the
service, not of the model, so the script refuses to record it.

<!-- MODEL_TABLE -->

Prices (USD per 1M tokens, standard paid tier, read from the Gemini pricing page on 2026-10-04):
`gemini-3.5-flash-lite` input 0.30 / output 2.50; `gemini-3.5-flash` input 1.50 / output 9.00.
Cost is an estimate computed from reported token counts.

**Selection rationale.**

<!-- SELECTION_RATIONALE -->

**How success is judged.** *Task success*: the status matches, plus route and priority when the ticket has an
unambiguous answer. *Valid output rate*: model decisions that passed validation on the first try, divided
by all decisions. *Correct action selection*: the intended tools were used (or none, when none was intended).

## 13. Evaluation evidence

| Evidence | File |
|---|---|
| 18 public cases, categories A to F plus normal tickets, run against a live server | `evaluation/public_cases.json`, `evaluation/public_results.json` |
| Multi-turn clarification test (vague ticket, then a one-word reply) | `evaluation/multi_turn_transcript.json` |
| Model comparison table and raw per-ticket data | `evaluation/model_comparison.md`, `.json` |
| 50 offline tests with a scripted model (every category, multi-turn, tools, prompts, validator) | `tests/` |

<!-- PUBLIC_RESULTS -->

The public cases use wording different from the sample tickets, and they are **not** the hidden Arena
tests. They check behaviour (status, stop reason, tool calls, error types), not literal text.

## 14. API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| GET | `/arena/manifest` | Name, domain, tools, fault types, limits |
| POST | `/arena/run` | The common Arena contract |
| POST | `/chat` | UI endpoint (adds `session_id`, `model`) |
| DELETE | `/chat/{session_id}` | New chat |
| GET | `/models` | Whitelisted, configured models (never keys) |

```json
POST /arena/run
{"task": "Ali Khan's account logged in at 3am from a device nobody recognises.",
 "external_context": [], "arena_config": {"max_steps": 6, "fault": "none"}}
```
```json
{"status": "completed", "final_response": "Route: security_team | Priority: critical ...",
 "steps": 5, "stop_reason": "goal_completed",
 "tool_calls": [{"step": 1, "tool": "search_login_logs", "attempt": 1, "outcome": "success", "latency_ms": 1.2}],
 "errors": [], "events": ["..."], "metrics": {"model_calls": 5, "input_tokens": 10172, "output_tokens": 673}}
```

Every step is logged (decision, validity, tool, outcome, stop reason) in `events`, `tool_calls`, the
console and `logs/runs.log`, so a run can be reconstructed fully.

## 15. Run locally

Python 3.12+ (developed on 3.14).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt          # Windows: .\.venv\Scripts\python.exe -m pip ...
cp .env.example .env                               # Windows: Copy-Item .env.example .env
# edit .env and set GEMINI_API_KEY=...
.venv/bin/python run.py                            # http://127.0.0.1:8000
```

| Variable | Purpose | Default |
|---|---|---|
| `GEMINI_API_KEY` | Provider key (secret, never commit) | empty |
| `MODEL_NAME` | Default model | `gemini-3.5-flash-lite` |
| `ALLOWED_MODELS` | Comma-separated whitelist for the UI and API | the two models above |
| `MAX_STEPS`, `MAX_TOOL_RETRIES`, `MAX_DECISION_REPAIRS`, `MAX_MODEL_RETRIES` | Loop limits | 6, 2, 2, 2 |
| `MAX_OUTPUT_TOKENS`, `TOOL_TIMEOUT_SECONDS`, `RUN_TIMEOUT_SECONDS` | Cost and time limits | 512, 5, 40 |
| `HOST`, `PORT` | Binding | 127.0.0.1, 8000 |

**Tests (free, offline, no key needed):**
```bash
.venv/bin/python -m unittest discover -s tests -t . -v
```
**Evidence scripts (call the real model, small cost; `--pause` avoids rate limits):**
```bash
.venv/bin/python evaluation/run_public_tests.py --url http://127.0.0.1:8000 --pause 10
.venv/bin/python evaluation/multi_turn_test.py
.venv/bin/python evaluation/compare_models.py
```

## 16. Deploy on Render

1. Push this folder to a **private** GitHub repository and invite the instructor.
2. In Render: New → Web Service → connect the repo, Python runtime, free plan.
3. Build: `pip install -r requirements.txt`. Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`. Health check: `/health`.
4. Add `GEMINI_API_KEY` as a **secret environment variable** (never in code or `.env.example`). `render.yaml` already sets the model names.
5. From outside your laptop, check `/health`, `/arena/manifest`, and `POST /arena/run` through `/docs`.

## 17. Limitations

- **Free hosting** may sleep after inactivity (the first request is slow) and restarts at any time.
- **Chat history is in memory**: lost on restart, which is why a single worker is required.
- **Sandbox reports and logs** live on ephemeral disk and disappear on restart.
- **Provider quota.** On a free Gemini key, bursts of calls can return `429`. The agent retries twice with backoff and then returns `model_unavailable`; sustained evaluation needs a key with enough quota.
- The data is a small fictional dataset, and the duplicate-ticket check is a simple word-overlap measure, not semantic search.
- Model behaviour is not perfectly deterministic. Tests use a scripted model for repeatability, and the public cases check behaviour over a live model.
- The comparison used one run per ticket per model, so small differences between models are not statistically meaningful.
- Chat is serialised per session (a second message while one is running gets `409`). There is no global rate limiter, so a public deployment relies on the model whitelist and the per-run caps for cost control.
