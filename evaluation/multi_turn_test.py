"""One multi-turn clarification test through POST /chat, saved as a transcript.

Turn 1 is vague, so the agent must ask. Turn 2 is only an account id, so the agent
must continue the SAME ticket (using chat history) instead of starting a new task.

Run in-process (default) or against a deployed server:
  python evaluation/multi_turn_test.py
  python evaluation/multi_turn_test.py --url https://YOUR-APP.onrender.com
"""
import argparse
import json
import sys
import uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx                                       # noqa: E402

HERE = Path(__file__).parent
TURNS = ["Something looks wrong with my account.", "ali.khan"]


def run(client, base: str) -> dict:
    session = 'multi-turn-' + uuid.uuid4().hex[:12]
    model = client.get(base + '/models').json()['models'][0]
    transcript = []
    for text in TURNS:
        reply = client.post(base + '/chat', json={'session_id': session, 'task': text, 'model': model}, timeout=120)
        reply.raise_for_status()
        data = reply.json()
        transcript.append(dict(user=text, status=data['status'], stop_reason=data['stop_reason'],
                               agent=data['final_response'], tools=[t['tool'] for t in data['tool_calls']],
                               steps=data['steps']))
        print(f"user : {text}\nagent: [{data['status']}] {data['final_response'][:200]}\n")
    client.delete(base + '/chat/' + session)
    first, second = transcript
    passed = (first['status'] == 'needs_clarification' and not first['tools']
              and second['status'] == 'completed' and len(second['tools']) >= 1)
    return dict(model=model, session_reset_after=True, passed=passed, transcript=transcript)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--url')
    args = parser.parse_args()
    if args.url:
        result = run(httpx.Client(), args.url.rstrip('/'))
    else:
        from fastapi.testclient import TestClient
        from app.main import app
        with TestClient(app) as client:
            result = run(client, '')
    (HERE / 'multi_turn_transcript.json').write_text(json.dumps(result, indent=2))
    print('PASS' if result['passed'] else 'FAIL', '- multi-turn clarification test')
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
