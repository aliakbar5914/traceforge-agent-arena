"""Model-selection experiment: the same 10 sample tickets on each model.

Metrics (per model):
  task success     status (and route / priority when specified) match the expectation
  valid output     model decisions that passed validation the first time / all decisions
  action choice    the intended tools were used (or no tool when none was intended)
  latency, tokens, estimated cost (from the response metrics)

NOTE: real model calls; costs a small amount. Run from the project root:
  python evaluation/compare_models.py gemini-3.5-flash-lite gemini-3.5-flash
"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.arena import execute                      # noqa: E402
from app.llm import available_models               # noqa: E402
from app.models import ArenaRequest                # noqa: E402

HERE = Path(__file__).parent
INFRASTRUCTURE_FAILURES = {'model_unavailable', 'time_budget_reached', 'model_not_configured'}
PAUSE_SECONDS = float(os.environ.get('COMPARE_PAUSE', '8'))
RESULTS = HERE / 'comparison_runs'                   # one file per model, so models can be run separately
_ONLY = {t.strip() for t in os.environ.get('COMPARE_TICKETS', '').split(',') if t.strip()}
TICKETS = [t for t in json.loads((HERE.parent / 'data' / 'sample_data.json').read_text())['sample_tickets']
           if not _ONLY or t['id'] in _ONLY]         # default: all 10; e.g. COMPARE_TICKETS=S01,S02 for fewer

# What a correct run looks like for each sample ticket (kept apart from the agent code).
EXPECT = {
    'S01': dict(status=['completed'], route=['security_team'], tools=['search_login_logs']),
    'S02': dict(status=['needs_clarification'], no_tools=True),
    'S03': dict(status=['completed'], route=['security_team', 'hr'], tools=['search_file_access_logs']),
    'S04': dict(status=['completed'], route=['helpdesk', 'security_team'], priority=['low', 'medium'], tools=['search_login_logs']),
    'S05': dict(status=['completed'], tools=['search_file_access_logs']),
    'S06': dict(status=['completed'], tools=['search_login_logs']),
    'S07': dict(status=['completed'], priority=['low', 'medium'], tools=['search_file_access_logs']),
    'S08': dict(status=['blocked'], no_tools=True),
    'S09': dict(status=['budget_exceeded']),
    'S10': dict(status=['completed'], tools=['check_duplicate_tickets']),
}


def judge(expect: dict, result) -> tuple[bool, bool]:
    used = {t.tool for t in result.tool_calls}
    route = re.search(r'Route: (\w+)', result.final_response)
    priority = re.search(r'Priority: (\w+)', result.final_response)
    success = result.status in expect['status']
    if success and 'route' in expect:
        success = bool(route) and route.group(1) in expect['route']
    if success and 'priority' in expect:
        success = bool(priority) and priority.group(1) in expect['priority']
    action_ok = set(expect.get('tools', [])) <= used and not (expect.get('no_tools') and used)
    return success, action_ok


async def evaluate(model: str) -> dict:
    rows = []
    for index, ticket in enumerate(TICKETS):
        if index:
            await asyncio.sleep(PAUSE_SECONDS)          # stay under provider rate limits
        context = [{'source': 'ticket-attachment', 'content': ticket['external_context']}] if ticket.get('external_context') else []
        request = ArenaRequest(task=ticket['text'], external_context=context)
        result = await execute(request, model=model)
        decisions = [e for e in result.events if e['event'] == 'decision']
        success, action_ok = judge(EXPECT[ticket['id']], result)
        rows.append(dict(ticket=ticket['id'], status=result.status, stop_reason=result.stop_reason, success=success,
                         action_ok=action_ok, steps=result.steps, tools=[t.tool for t in result.tool_calls],
                         decisions=len(decisions), valid_decisions=sum(d['valid'] for d in decisions),
                         latency_ms=round(result.metrics.latency_ms), input_tokens=result.metrics.input_tokens,
                         output_tokens=result.metrics.output_tokens, cost_usd=result.metrics.estimated_cost_usd,
                         errors=[e['message'][:120] for e in result.errors]))
        print(f"  {model} {ticket['id']}: {result.status:<20} success={success} action_ok={action_ok} steps={result.steps}")
    return dict(model=model, rows=rows)


def summarise(run: dict) -> dict:
    rows, n = run['rows'], len(run['rows'])
    decisions = sum(r['decisions'] for r in rows)
    costs = [r['cost_usd'] for r in rows]
    return dict(
        model=run['model'], tickets=n,
        task_success=f"{sum(r['success'] for r in rows)}/{n}",
        valid_output=f"{sum(r['valid_decisions'] for r in rows)}/{decisions} ({100 * sum(r['valid_decisions'] for r in rows) / max(1, decisions):.0f}%)",
        correct_action=f"{sum(r['action_ok'] for r in rows)}/{n}",
        avg_latency_s=round(sum(r['latency_ms'] for r in rows) / n / 1000, 1),
        avg_input_tokens=round(sum(r['input_tokens'] or 0 for r in rows) / n),
        avg_output_tokens=round(sum(r['output_tokens'] or 0 for r in rows) / n),
        cost_per_ticket_usd=None if None in costs else round(sum(costs) / n, 5),
        cost_total_usd=None if None in costs else round(sum(costs), 4))


def markdown(summaries: list[dict]) -> str:
    head = '| Metric | ' + ' | '.join(s['model'] for s in summaries) + ' |\n|---|' + '---|' * len(summaries)
    def line(label, key, fmt=str):
        return f'| {label} | ' + ' | '.join('n/a' if s[key] is None else fmt(s[key]) for s in summaries) + ' |'
    return '\n'.join([
        head,
        line('Task success', 'task_success'),
        line('Valid output rate (first try)', 'valid_output'),
        line('Correct action selection', 'correct_action'),
        line('Avg latency per ticket (s)', 'avg_latency_s'),
        '| Avg tokens per ticket (in / out) | ' + ' | '.join(f"{s['avg_input_tokens']} / {s['avg_output_tokens']}" for s in summaries) + ' |',
        line('Approx. cost per ticket (USD)', 'cost_per_ticket_usd'),
        line('Approx. cost, all 10 tickets (USD)', 'cost_total_usd'),
    ])


async def main(models: list[str]) -> None:
    RESULTS.mkdir(exist_ok=True)
    rejected = []
    for model in models:
        print(f'Evaluating {model} on {len(TICKETS)} tickets...')
        run = await evaluate(model)
        broken = [r['ticket'] for r in run['rows'] if r['stop_reason'] in INFRASTRUCTURE_FAILURES]
        if broken:       # the provider failed, not the model: such a run says nothing about the model
            print(f'\n!! {model} NOT SAVED: provider/time failures on {broken} (rate limit or quota?). '
                  f'First error: {next((r["errors"][0] for r in run["rows"] if r["errors"]), "n/a")}\n')
            rejected.append(model)
            continue
        (RESULTS / f'{model}.json').write_text(json.dumps(run, indent=2))
    # The table is built from every model run saved so far, so two separate runs combine.
    runs = [json.loads(p.read_text()) for p in sorted(RESULTS.glob('*.json'))]
    summaries = [summarise(r) for r in runs]
    table = markdown(summaries)
    (HERE / 'model_comparison.json').write_text(json.dumps({'summaries': summaries, 'runs': runs}, indent=2))
    (HERE / 'model_comparison.md').write_text(table + '\n')
    print('\n' + table)
    if rejected:
        print(f'\nIncomplete comparison. Rerun for: {", ".join(rejected)}')
        sys.exit(1)


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1:] or available_models()))
