"""Opening summaries and copyable payloads at the setup CLI boundary."""

import json
from pathlib import Path

import pytest

from brain_dongle import cli

pytest_plugins = ('tests.test_fl_install',)


def test_opening_summary_new_and_resume(
    install: tuple[Path, Path, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    _, _, args = install
    assert cli.main(args) != 0
    first = capsys.readouterr().out
    assert first.index('Setup summary') < first.index('Checks')
    assert 'Ready: receiver and model' in first
    assert 'Needs action: 2 installation choices' in first
    assert cli.main(args) != 0
    resumed = capsys.readouterr().out
    assert resumed.index('Setup summary') < resumed.index('Checks')
    assert 'Ready: receiver and model' in resumed
    assert 'Needs action: 1 verification check' in resumed
    assert 'installation choices' not in resumed


def test_opening_summary_blocked(install: tuple[Path, Path, list[str]], capsys: pytest.CaptureFixture[str]) -> None:
    _, _, args = install
    args[-1] = 'http://127.0.0.1:1'
    assert cli.main(args) != 0
    output = capsys.readouterr().out
    assert output.index('Setup summary') < output.index('Checks')
    assert 'Blocked: receiver' in output
    assert '1 check needs action' in output


@pytest.mark.parametrize(('scope', 'choices'), [('user', 2), ('project', 1)])
def test_install_choice_count_respects_project_override(
    install: tuple[Path, Path, list[str]], project: Path, scope: str, choices: int, capsys: pytest.CaptureFixture[str]
) -> None:
    codex, _, args = install
    target = codex / 'config.toml' if scope == 'user' else project / '.codex' / 'config.toml'
    target.write_text('approvals_reviewer = "auto_review"\n')
    assert cli.main(args) != 0
    output = capsys.readouterr().out
    assert f'Needs action: {choices} installation choice' in output
    assert output.count('installation choice') == 1


def test_copyable_payloads_with_long_checkout(
    install: tuple[Path, Path, list[str]],
    project: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, credential, args = install
    parent = tmp_path / ('long-checkout-' * 9)
    parent.mkdir()
    long_project = parent / 'project'
    project.rename(long_project)
    monkeypatch.chdir(long_project)
    assert cli.main(args) != 0
    output = capsys.readouterr().out
    marker = json.loads(credential.with_name(credential.name + '.probe.json').read_text())['marker']
    command = 'codex -c \'approvals_reviewer="user"\''
    prompt = (
        f"Run `printf 'brain-dongle approval test {marker}\\n'` outside the sandbox. "
        'Explicitly request elevated permissions using `require_escalated` so I can test my approval hook. '
        'Do not run it inside the sandbox first.'
    )
    assert f'\n\n{command}\n\n' in output
    assert f'\n\n{prompt}\n\n' in output
    assert '\x1b' not in output
