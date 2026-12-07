import shutil
import subprocess
from pathlib import Path

from tests import hookstub

ROOT = Path(__file__).parent.parent
CODEX_HOOK = ROOT / 'hooks' / 'codex-session-start.sh'
PI_TEST = ROOT / 'tests' / 'pi_extension_test.mjs'
TOKEN = 'test-token'


def test_codex_hook_posts_body_token_and_tool(tmp_path: Path) -> None:
    env = hookstub.stub_curl(tmp_path)
    (tmp_path / 'token').write_text(TOKEN + '\n')
    body = '{"session_id":"c-1","cwd":"/x","hook_event_name":"SessionStart"}'
    done = hookstub.run_hook(CODEX_HOOK, env, body)
    assert done.returncode == 0
    argv = (tmp_path / 'argv').read_text()
    assert TOKEN not in argv  # argv shows in `ps`
    assert f'Authorization: Bearer {TOKEN}' in (tmp_path / 'headers').read_text()
    assert '/prime?tool=codex' in argv
    assert 'http://brain-dongle:8765/prime' in argv
    assert (tmp_path / 'stdin').read_text() == body
    assert done.stdout.strip() == '{"stub":true}'


def test_codex_hook_reads_the_remote_of_its_working_directory(tmp_path: Path) -> None:
    env = hookstub.stub_curl(tmp_path)
    (tmp_path / 'token').write_text(TOKEN)
    repo = tmp_path / 'proj'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
    subprocess.run(['git', 'remote', 'add', 'origin', 'git@example.com:acme/web.git'], cwd=repo, check=True)
    done = subprocess.run(
        ['bash', str(CODEX_HOOK)],
        input='{}',
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
        timeout=20,
        check=False,
    )
    assert done.returncode == 0
    assert 'X-Git-Remote: git@example.com:acme/web.git' in (tmp_path / 'headers').read_text()


def test_codex_hook_exits_0_without_a_token_file(tmp_path: Path) -> None:
    env = hookstub.stub_curl(tmp_path)
    assert hookstub.run_hook(CODEX_HOOK, env).returncode == 0
    assert not (tmp_path / 'argv').exists()


def test_codex_hook_exits_0_when_curl_fails(tmp_path: Path) -> None:
    env = hookstub.stub_curl(tmp_path, exit_code=22)
    (tmp_path / 'token').write_text(TOKEN)
    assert hookstub.run_hook(CODEX_HOOK, env).returncode == 0


def test_pi_extension() -> None:
    node = shutil.which('node')
    assert node is not None, 'node is missing: the dev shell and CI provide Node 24'
    done = subprocess.run(
        [node, '--experimental-strip-types', str(PI_TEST)], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
