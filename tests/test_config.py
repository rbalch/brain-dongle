import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from brain_dongle.config import Config, load


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / 'config.toml'
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('BDONGLE_CONFIG', raising=False)
    monkeypatch.delenv('BDONGLE_DATABASE_URL', raising=False)


def test_missing_file_gives_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('BDONGLE_CONFIG', str(tmp_path / 'nope.toml'))
    cfg = load()
    assert cfg.database_url == 'postgresql:///braindongle'
    assert cfg.inbox == Path('/var/lib/braindongle/inbox')
    assert cfg.archive == Path('/var/lib/braindongle/archive')
    assert cfg.hosts == {}


def test_env_database_url_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(tmp_path, 'database_url = "postgresql:///from_file"\n')
    monkeypatch.setenv('BDONGLE_CONFIG', str(path))
    assert load().database_url == 'postgresql:///from_file'
    monkeypatch.setenv('BDONGLE_DATABASE_URL', 'postgresql:///from_env')
    assert load().database_url == 'postgresql:///from_env'


def test_host_max_silent_nights(tmp_path: Path) -> None:
    path = write(tmp_path, '[hosts.x1]\nmax_silent_nights = 3\n[hosts.other]\n')
    cfg = load(path)
    assert isinstance(cfg, Config)
    assert cfg.hosts['x1'].max_silent_nights == 3
    assert cfg.hosts['other'].max_silent_nights == 1


def test_unknown_top_level_key_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='bogus'):
        load(write(tmp_path, 'bogus = 1\n'))


def test_unknown_host_key_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='bogus'):
        load(write(tmp_path, '[hosts.x1]\nbogus = 1\n'))


@pytest.mark.parametrize(
    ('text', 'key'),
    [
        ('[hosts.x1]\nmax_silent_nights = 2.7\n', 'max_silent_nights'),
        ('[hosts.x1]\nmax_silent_nights = true\n', 'max_silent_nights'),
        ('[hosts.x1]\nmax_silent_nights = "3"\n', 'max_silent_nights'),
        ('inbox = 5\n', 'inbox'),
        ('archive = 5\n', 'archive'),
        ('database_url = 5\n', 'database_url'),
    ],
)
def test_wrong_value_type_raises_naming_key(tmp_path: Path, text: str, key: str) -> None:
    with pytest.raises(ValueError, match=key):
        load(write(tmp_path, text))


@pytest.mark.parametrize('key', ['slack_webhook_file', 'slack_webhook_credential'])
def test_webhook_keys_are_unknown(tmp_path: Path, key: str) -> None:
    with pytest.raises(ValueError, match=rf'unknown config key\(s\) in top level: {key}'):
        load(write(tmp_path, f'{key} = "x"\n'))


@pytest.mark.parametrize(
    'bad',
    [
        'ftp://x',
        'ssh://',
        'ssh://h:0',
        'ssh://h/x',
        'ssh://h:65536',
        'ssh://:22',
        'Local',
        'ssh://-oFoo/',
        'ssh://ryan@-x',
    ],
)
def test_bad_pull_target(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match=r'pull in \[hosts\.h\] must be'):
        load(write(tmp_path, f'[hosts.h]\npull = "{bad}"\n'))


@pytest.mark.parametrize('good', ['local', 'ssh://cortex', 'ssh://ryan@cortex:2222', 'ssh://cortex/'])
def test_good_pull_target(tmp_path: Path, good: str) -> None:
    assert load(write(tmp_path, f'[hosts.h]\npull = "{good}"\n')).hosts['h'].pull == good


def test_pull_defaults_to_none(tmp_path: Path) -> None:
    assert load(write(tmp_path, '[hosts.h]\n')).hosts['h'].pull is None


def test_ssh_key_is_unknown(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='ssh_key'):
        load(write(tmp_path, 'ssh_key = "/x"\n'))


def test_slack_and_secrets_keys_default_none(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, ''))
    assert cfg.slack_channel is None
    assert cfg.secrets_file is None
    assert cfg.secrets_credential is None


def test_slack_and_secrets_keys_parse(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'slack_channel = "C0123456789"\nsecrets_credential = "secrets"\n'))
    assert cfg.slack_channel == 'C0123456789'
    assert cfg.secrets_credential == 'secrets'
    cfg = load(write(tmp_path, 'secrets_file = "/etc/x/secrets.toml"\n'))
    assert cfg.secrets_file == Path('/etc/x/secrets.toml')


@pytest.mark.parametrize(
    ('text', 'key'),
    [
        ('slack_channel = "general"\n', 'slack_channel must be a Slack channel ID'),
        ('secrets_credential = "a/b"\n', 'secrets_credential must match'),
        ('secrets_file = "/x"\nsecrets_credential = "s"\n', 'set only one of secrets_file and secrets_credential'),
    ],
)
def test_bad_slack_and_secrets_keys(tmp_path: Path, text: str, key: str) -> None:
    with pytest.raises(ValueError, match=key):
        load(write(tmp_path, text))


@pytest.mark.parametrize(
    'text',
    [
        'slack_allowed_users = ["ryan"]\n',
        'slack_allowed_users = "UFAKEUSER1"\n',
        'slack_allowed_users = ["UFAKEUSER1\\n"]\n',
    ],
)
def test_bad_slack_allowed_users(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match='slack_allowed_users must be a list of Slack user IDs'):
        load(write(tmp_path, text))


def test_slack_allowed_users_parse_and_default(tmp_path: Path) -> None:
    assert load(write(tmp_path, '')).slack_allowed_users == ()
    cfg = load(write(tmp_path, 'slack_allowed_users = ["UFAKEUSER1", "WFAKEUSER2"]\n'))
    assert cfg.slack_allowed_users == ('UFAKEUSER1', 'WFAKEUSER2')


def test_embed_keys_default_none(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, ''))
    assert cfg.embed_url is None
    assert cfg.embed_model is None


def test_embed_keys_parse_and_slash_is_appended(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'embed_url = "http://127.0.0.1:8082/v1"\nembed_model = "m"\n'))
    assert cfg.embed_url == 'http://127.0.0.1:8082/v1/'
    assert cfg.embed_model == 'm'
    cfg = load(write(tmp_path, 'embed_url = "https://h/v1/"\nembed_model = "m"\n'))
    assert cfg.embed_url == 'https://h/v1/'


@pytest.mark.parametrize(
    'text',
    [
        'embed_url = "http://h/v1/"\n',
        'embed_model = "m"\n',
        'embed_url = "http://h/v1/"\nembed_model = ""\n',
    ],
    ids=['url-alone', 'model-alone', 'url-with-empty-model'],
)
def test_embed_one_without_the_other(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match=r'(?s)(?=.*embed_url)(?=.*embed_model)') as caught:
        load(write(tmp_path, text))
    assert 'unknown' not in str(caught.value)


def test_embed_url_needs_http(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r'http://.*https://|https?://'):
        load(write(tmp_path, 'embed_url = "ftp://h/v1/"\nembed_model = "m"\n'))


def test_embed_empty_strings_are_unset(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'embed_url = ""\nembed_model = ""\n'))
    assert cfg.embed_url is None
    assert cfg.embed_model is None


def test_embed_url_without_host_is_a_value_error(tmp_path: Path) -> None:
    for url in ('http://[::1/v1/', 'http:///v1/'):
        with pytest.raises(ValueError, match=r'http://.*https://.*host'):
            load(write(tmp_path, f'embed_url = "{url}"\nembed_model = "m"\n'))


def test_embed_url_error_does_not_echo_credentials(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as caught:
        load(write(tmp_path, 'embed_url = "ftp://user:pw@h/"\nembed_model = "m"\n'))
    assert 'pw' not in str(caught.value)
    assert 'user' not in str(caught.value)


def test_llm_keys_default_none(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, ''))
    assert cfg.llm_url is None
    assert cfg.llm_model is None


@pytest.mark.parametrize(
    'text',
    [
        'llm_url = "http://h/v1/"\n',
        'llm_model = "m"\n',
        'llm_url = "http://h/v1/"\nllm_model = ""\n',
    ],
    ids=['url-alone', 'model-alone', 'url-with-empty-model'],
)
def test_llm_one_without_the_other(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match=r'^llm_url and llm_model must be set together \(one is missing or empty\)$'):
        load(write(tmp_path, text))


def test_llm_url_needs_http(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r'^config key llm_url must be an http:// or https:// URL with a host$'):
        load(write(tmp_path, 'llm_url = "ftp://h/v1/"\nllm_model = "m"\n'))


def test_llm_empty_strings_are_unset(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'llm_url = ""\nllm_model = ""\n'))
    assert cfg.llm_url is None
    assert cfg.llm_model is None


def test_llm_url_slash_is_appended(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'llm_url = "http://127.0.0.1:8081/v1"\nllm_model = "m"\n'))
    assert cfg.llm_url == 'http://127.0.0.1:8081/v1/'
    assert cfg.llm_model == 'm'


def test_host_skip_patterns(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, '[hosts.x1]\nskip = ["* * * * sat,sun"]\n[hosts.other]\n'))
    assert [p.text for p in cfg.hosts['x1'].skip] == ['* * * * sat,sun']
    assert cfg.hosts['other'].skip == ()


@pytest.mark.parametrize('value', ['"* * * * sat"', '[1]', '["* * * sat"]'])
def test_host_skip_rejects_bad_values(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError, match=r'skip in \[hosts\.x1\]'):
        load(write(tmp_path, f'[hosts.x1]\nskip = {value}\n'))


def test_skip_reads_local_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = load(write(tmp_path, '[hosts.x1]\nskip = ["* * * * sat,sun"]\n')).hosts['x1']
    monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    try:
        assert host.skipped(datetime(2026, 12, 5, 3, 0, tzinfo=UTC)) is None  # Friday 22:00 in New York
        assert host.skipped(datetime(2026, 12, 5, 6, 0, tzinfo=UTC)) is not None  # Saturday 01:00
    finally:
        monkeypatch.undo()
        time.tzset()


def test_expected_time_leaves_out_skipped_time(tmp_path: Path) -> None:
    host = load(write(tmp_path, '[hosts.x1]\nskip = ["* 0-11 * * *"]\n')).hosts['x1']
    since = datetime(2026, 12, 5, 0, 0).astimezone()
    assert host.expected_time(since, since + timedelta(days=2)) == timedelta(hours=24)
    assert host.expected_time(since, since) == timedelta(0)
    assert load(write(tmp_path, '[hosts.x1]\n')).hosts['x1'].expected_time(since, since + timedelta(days=40)) == (
        timedelta(days=40)
    )


def test_expected_time_counts_old_time_in_full(tmp_path: Path) -> None:
    """A pattern cannot hide an outage longer than the lookback: time before it counts as silent."""
    host = load(write(tmp_path, '[hosts.x1]\nskip = ["* * * * *"]\n')).hosts['x1']
    until = datetime(2026, 12, 25, 0, 0).astimezone()
    assert host.expected_time(until - timedelta(days=20), until) == timedelta(days=6)


def test_serve_defaults(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, ''))
    assert (cfg.serve_host, cfg.serve_port) == ('127.0.0.1', 8765)


def test_serve_keys_parse(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'serve_host = "0.0.0.0"\nserve_port = 9000\n'))
    assert (cfg.serve_host, cfg.serve_port) == ('0.0.0.0', 9000)


@pytest.mark.parametrize(
    'text',
    [
        'serve_port = 0',
        'serve_port = 65536',
        'serve_port = true',
        'serve_port = "80"',
        'serve_host = ""',
        'serve_host = 5',
    ],
)
def test_bad_serve_keys(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match='serve_'):
        load(write(tmp_path, text + '\n'))


def test_judge_defaults_off(tmp_path: Path) -> None:
    assert load(write(tmp_path, '')).judge is False
    assert Config().judge is False


def test_judge_true_loads(tmp_path: Path) -> None:
    assert load(write(tmp_path, 'judge = true\n')).judge is True
    assert load(write(tmp_path, 'judge = false\n')).judge is False


@pytest.mark.parametrize('text', ['judge = 1', 'judge = "yes"', 'judge = 0', 'judge = "true"'])
def test_judge_must_be_a_real_bool(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match='judge'):
        load(write(tmp_path, text + '\n'))


def test_decision_keys_default_none(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, ''))
    assert asdict(cfg)['decision_url'] is None
    assert asdict(cfg)['decision_model'] is None


def test_decision_keys_parse(tmp_path: Path) -> None:
    cfg = load(write(tmp_path, 'decision_url = "http://127.0.0.1:8082"\ndecision_model = "model"\n'))
    assert asdict(cfg)['decision_url'].rstrip('/') == 'http://127.0.0.1:8082'
    assert asdict(cfg)['decision_model'] == 'model'


@pytest.mark.parametrize(
    'text',
    [
        'decision_url = "http://h"\n',
        'decision_model = "m"\n',
        'decision_url = "http://h"\ndecision_model = ""\n',
        'decision_url = "ftp://h"\ndecision_model = "m"\n',
        'decision_url = "http:///path"\ndecision_model = "m"\n',
        'decision_url = "http://h:bad"\ndecision_model = "m"\n',
        'decision_url = "http://u:p@h"\ndecision_model = "m"\n',
        'decision_url = "http://h/?q=v"\ndecision_model = "m"\n',
        'decision_url = "http://h"\ndecision_model = " "\n',
    ],
)
def test_decision_config_rejects_invalid_values(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match=r'decision_(url|model)'):
        load(write(tmp_path, text))
