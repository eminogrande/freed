"""Routing may save work, but it must never omit a test or turn an incomplete release green."""
import argparse
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import conftest

ROOT = Path(__file__).resolve().parents[1]
ci = SimpleNamespace(**runpy.run_path(str(ROOT / '.github/scripts/ci.py')))
BASE = 'a' * 40


@pytest.mark.parametrize('path', [
    'README.md', 'README.zh-CN.md', 'CONTRIBUTING.md', 'CHANGELOG.md', 'LICENSE',
    'docs/releasing.md', 'docs/images/preview.png', 'docs/中文说明.md',
])
def test_documentation_allowlist(path):
    assert ci.documentation(path)


@pytest.mark.parametrize('path', [
    'src/freehand/ui.py', 'src/freehand/prompt.md', 'tests/README.md', '.github/workflows/ci.yml',
    'tests/test_ci.py', 'pyproject.toml', 'uv.lock', 'AGENTS.md', 'docs/script.py', 'docs/site.js',
    'docs/package.json', 'README.py', 'new-file',
])
def test_unknown_and_executable_paths_require_full_checks(path):
    assert not ci.documentation(path)


def route(paths, event_name='push', ref='refs/heads/main', workflow='CI', base=BASE):
    event = {'before': base, 'pull_request': {'base': {'sha': base}}}
    return ci.full_checks(event_name, ref, workflow, event, lambda _: paths)


@pytest.mark.parametrize('event', ['push', 'pull_request'])
def test_docs_only_changes_skip_heavy_checks_but_mixed_changes_do_not(event):
    assert not route(['README.md', 'docs/releasing.md'], event_name=event)
    assert route(['README.md', 'src/freehand/ui.py'], event_name=event)
    assert route([], event_name=event)


@pytest.mark.parametrize('event,ref,workflow', [
    ('push', 'refs/tags/v1.0', 'Release'),
    ('push', 'refs/tags/v1.0', 'CI'),
    ('workflow_dispatch', 'refs/heads/main', 'Another workflow (explicit)'),
    ('workflow_dispatch', 'refs/heads/main', 'CI'),
    ('push', 'refs/heads/main', 'Another release caller'),
    ('workflow_call', 'refs/heads/main', 'CI'),
])
def test_release_and_unknown_callers_always_run_full_checks(event, ref, workflow):
    assert route(['README.md'], event, ref, workflow)


@pytest.mark.parametrize('base', [None, '', '0' * 40, '--output=somewhere', 'not-a-commit'])
def test_missing_or_untrusted_diff_bases_fall_back_to_full_checks(base):
    assert route(['README.md'], base=base)


def test_diff_errors_fall_back_to_full_checks():
    def unavailable(base):
        raise subprocess.CalledProcessError(128, ['git', 'diff'])
    assert ci.full_checks('push', 'refs/heads/main', 'CI', {'before': BASE}, unavailable)


def test_real_git_diff_includes_deleted_sources_when_renamed_into_docs(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(tmp_path), *args], stderr=subprocess.DEVNULL).decode().strip()
    git('init')
    monkeypatch.setenv('GIT_AUTHOR_NAME', 'CI fixture')
    monkeypatch.setenv('GIT_COMMITTER_NAME', 'CI fixture')
    monkeypatch.setenv('GIT_AUTHOR_EMAIL', 'fixture@example.invalid')
    monkeypatch.setenv('GIT_COMMITTER_EMAIL', 'fixture@example.invalid')
    (tmp_path / 'source.py').write_text('pass\n')
    git('add', '.')
    git('commit', '-m', 'Initial source')
    base = git('rev-parse', 'HEAD')
    git('mv', 'source.py', 'README.md')
    git('commit', '-m', 'Move source into docs')
    monkeypatch.chdir(tmp_path)
    assert set(ci.changed_files(base)) == {'source.py', 'README.md'}
    assert ci.full_checks('push', 'refs/heads/main', 'CI', {'before': base}, ci.changed_files)


def results(full='true'):
    needs = {name: {'result': 'success'} for name in ci.CHECKS}
    needs['scope']['outputs'] = {'full': full}
    return needs


def test_complete_checks_pass_and_documented_skips_are_accepted():
    assert ci.failures(results()) == []
    needs = results('false')
    for name in ci.CHECKS:
        if name not in {'scope', 'quality'}:
            needs[name]['result'] = 'skipped'
    assert ci.failures(needs) == []


@pytest.mark.parametrize('name', ci.CHECKS)
@pytest.mark.parametrize('result', ['failure', 'cancelled', 'skipped', 'timed_out', 'unknown'])
def test_full_ci_fails_closed_for_every_incomplete_check(name, result):
    needs = results()
    needs[name]['result'] = result
    assert ci.failures(needs)


@pytest.mark.parametrize('name', ci.CHECKS)
def test_documentation_routing_cannot_hide_a_failed_job(name):
    needs = results('false')
    needs[name]['result'] = 'failure'
    assert ci.failures(needs)


@pytest.mark.parametrize('full', ['', None, 'maybe'])
def test_missing_scope_output_never_passes(full):
    assert ci.failures(results(full))


def test_result_gate_rejects_missing_or_unaccounted_checks():
    assert ci.failures({})
    needs = results()
    needs['unaccounted-job'] = {'result': 'failure'}
    assert ci.failures(needs)
    del needs['unaccounted-job'], needs['core']
    assert ci.failures(needs)


def test_gate_and_workflow_account_for_the_same_jobs():
    import re
    source = (ROOT / '.github/workflows/ci.yml').read_text().split('jobs:', 1)[1]
    assert set(re.findall(r'^  ([\w-]+):$', source, re.MULTILINE)) == {*ci.CHECKS, 'result'}


@pytest.mark.parametrize('value', ['0/3', '4/3', '1/0', '-1/3', 'one/3', '1', '1/2/3', ''])
def test_invalid_shards_are_usage_errors(value):
    with pytest.raises(argparse.ArgumentTypeError, match='INDEX/COUNT'):
        conftest.shard(value)


def test_shard_numbers_are_one_based():
    assert conftest.shard('1/3') == (1, 3)
    assert conftest.shard('3/3') == (3, 3)


def test_core_job_dumps_thread_stacks_when_a_test_stalls():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text()
    section = workflow.split('\n  core:', 1)[1].split('\n  runtime-python39:', 1)[0]
    assert '-o faulthandler_timeout=120' in section


def test_real_collection_shards_partition_every_test_once():
    def collect(*args):
        result = subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q', *args],
                                cwd=ROOT, env={**os.environ, 'PYTHONHASHSEED': 'random'},
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        return {line for line in result.stdout.splitlines() if line.startswith('tests/') and '::' in line}
    all_tests = collect()
    shards = [collect(f'--shard={index}/3') for index in range(1, 4)]
    assert all(shards) and set.union(*shards) == all_tests
    assert sum(map(len, shards)) == len(all_tests)
    assert shards[0] == collect('--shard=1/3')


def test_parallel_shard_runner_passes_all_shards_and_reports_failures(tmp_path):
    script = tmp_path / 'fake_pytest.py'
    script.write_text(
        'import pathlib, sys\n'
        'shard = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--shard="))\n'
        'junit = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--junitxml="))\n'
        'pathlib.Path(junit).write_text(shard)\n'
        'print(f"ran {shard}")\n'
        'if "--fail-on" in sys.argv and shard == sys.argv[sys.argv.index("--fail-on") + 1]:\n'
        '    raise SystemExit(1)\n'
    )
    junit_dir = tmp_path / 'results'
    junit_pattern = f'--junitxml={junit_dir}/core-shard-{{shard}}.xml'
    ok = subprocess.run(
        [sys.executable, str(ROOT / '.github/scripts/ci.py'), 'parallel', '--shards', '3',
         '--', sys.executable, str(script), junit_pattern],
        capture_output=True, text=True, timeout=15,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert {p.name: p.read_text() for p in junit_dir.glob('*.xml')} == {
        'core-shard-1.xml': '1/3', 'core-shard-2.xml': '2/3', 'core-shard-3.xml': '3/3',
    }
    fail = subprocess.run(
        [sys.executable, str(ROOT / '.github/scripts/ci.py'), 'parallel', '--shards', '3',
         '--', sys.executable, str(script), junit_pattern, '--fail-on', '2/3'],
        capture_output=True, text=True, timeout=15,
    )
    assert fail.returncode == 1
    assert 'Shard 1/3 (exit 0)' in fail.stdout and 'Shard 2/3 (exit 1)' in fail.stdout
    assert 'Shard 3/3 (exit 0)' in fail.stdout


def test_core_job_uses_in_runner_parallel_shards():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text()
    section = workflow.split('\n  core:', 1)[1].split('\n  runtime-python39:', 1)[0]
    assert 'ci.py parallel --shards 3 --' in section


@pytest.mark.parametrize('failed', [False, True])
def test_result_entrypoint_sets_exit_status_and_writes_the_job_summary(tmp_path, monkeypatch, failed):
    needs = results()
    if failed:
        needs['core']['result'] = 'failure'
    summary = tmp_path / 'summary.md'
    monkeypatch.setenv('CI_NEEDS', json.dumps(needs))
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    result = subprocess.run([sys.executable, str(ROOT / '.github/scripts/ci.py'), 'result'],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == int(failed), result.stderr
    assert '| core | ' + ('failure' if failed else 'success') + ' |' in summary.read_text()
    assert 'All required checks passed.' in result.stdout if not failed else 'core: failure' in result.stdout
