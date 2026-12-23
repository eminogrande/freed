"""Journal history replay agrees with the raw journal, including after a rewind."""
import json

from freehand import control, session


def append(d, *events):
    with (d / 'log' / 'journal.jsonl').open('a', encoding='utf-8') as stream:
        for event in events:
            stream.write(json.dumps(event) + '\n')


def test_history_after_a_rewind_matches_the_journal(tmp_path):
    d = session.create(tmp_path, interactive=True)
    (d / 'log').mkdir(exist_ok=True)
    append(d, dict(kind='user', text='First'), dict(kind='assistant', text='Answer'),
           dict(kind='rewind', users=0), dict(kind='user', text='Replacement'))
    history = control.history(d)
    assert [e['type'] for e in history] == ['user']
    assert [e['text'] for e in history] == ['Replacement']
