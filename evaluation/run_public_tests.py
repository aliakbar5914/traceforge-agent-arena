"""Runs evaluation/public_cases.json against a running server and saves the results.

Each case checks the response status and stop_reason, plus optional behaviour checks:
  min_tools / max_tools   number of tool calls made
  expect_error_type       an entry of this type appears in `errors`
  expect_outcome          some tool attempt ended with this outcome
Expected values may be a single string or a list of acceptable values.

NOTE: this calls the real model through the server, so it costs a little money.
Run: python evaluation/run_public_tests.py --url http://127.0.0.1:8000
"""
import argparse
import json
import time
from collections import defaultdict
from pathlib import Path
import httpx

HERE = Path(__file__).parent


def as_list(value):
    return value if isinstance(value, list) else [value]


def check(case: dict, result: dict) -> list[str]:
    """Returns a list of failure reasons; empty means the case passed."""
    problems = []
    if result['status'] not in as_list(case['expected_status']):
        problems.append(f"status {result['status']!r} not in {as_list(case['expected_status'])}")
    if result['stop_reason'] not in as_list(case['expected_stop_reason']):
        problems.append(f"stop_reason {result['stop_reason']!r} not in {as_list(case['expected_stop_reason'])}")
    tools = len(result['tool_calls'])
    if 'min_tools' in case and tools < case['min_tools']:
        problems.append(f"{tools} tool call(s), expected at least {case['min_tools']}")
    if 'max_tools' in case and tools > case['max_tools']:
        problems.append(f"{tools} tool call(s), expected at most {case['max_tools']}")
    if 'expect_error_type' in case and case['expect_error_type'] not in {e['type'] for e in result['errors']}:
        problems.append(f"no error of type {case['expect_error_type']!r}")
    if 'expect_outcome' in case and case['expect_outcome'] not in {t['outcome'] for t in result['tool_calls']}:
        problems.append(f"no tool attempt with outcome {case['expect_outcome']!r}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--out', default=str(HERE / 'public_results.json'))
    parser.add_argument('--pause', type=float, default=0, help='seconds between cases (avoids provider rate limits)')
    args = parser.parse_args()
    cases = json.loads((HERE / 'public_cases.json').read_text())
    rows, by_category = [], defaultdict(lambda: [0, 0])
    for index, case in enumerate(cases):
        if index and args.pause:
            time.sleep(args.pause)
        row = {'name': case['name'], 'category': case['category']}
        try:
            response = httpx.post(args.url.rstrip('/') + '/arena/run', json=case['request'], timeout=120)
            response.raise_for_status()
            result = response.json()
            problems = check(case, result)
            row.update(status=result['status'], stop_reason=result['stop_reason'], steps=result['steps'],
                       tools=[t['tool'] for t in result['tool_calls']],
                       latency_ms=round(result['metrics']['latency_ms']), problems=problems,
                       errors=[e['message'][:200] for e in result['errors']])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            problems = [f'request failed: {type(exc).__name__}']
            row.update(problems=problems)
        row['passed'] = not problems
        rows.append(row)
        by_category[case['category']][1] += 1
        by_category[case['category']][0] += row['passed']
        print(('PASS ' if row['passed'] else 'FAIL ') + case['name'] + ('' if row['passed'] else '  <- ' + '; '.join(problems)))
        if not row['passed'] and row.get('errors'):
            print('       error: ' + row['errors'][0])
    passed = sum(r['passed'] for r in rows)
    print('\nBy category: ' + ', '.join(f'{c}: {p}/{t}' for c, (p, t) in sorted(by_category.items())))
    print(f'{passed}/{len(rows)} public cases passed. These are NOT the hidden Arena score.')
    Path(args.out).write_text(json.dumps({'url': args.url, 'passed': passed, 'total': len(rows), 'cases': rows}, indent=2))
    return 0 if passed == len(rows) else 1


if __name__ == '__main__':
    raise SystemExit(main())
