"""Inspect Spark prerequisites over a bounded, read-only SSH probe."""

import json
import re
import shlex
import subprocess
from datetime import UTC, datetime
from typing import Any

from brain_dongle.config import TrainDoctorConfig

# Runs with the Spark's Python standard library. Each check reports missing
# evidence as null so a partial response cannot establish readiness.
REMOTE_PROBE = r"""
import hashlib
import http.client
import json
import math
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

work, base, port, model, trainer, converter, unit = sys.argv[1:8]
ports = list(dict.fromkeys([int(port), *map(int, sys.argv[8:])]))
MAX_HTTP = 4 * 1024 * 1024
MAX_HEADER = 16 * 1024 * 1024


def read_checks(check, *args):
    try:
        return check(*args)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, http.client.HTTPException):
        return None


def memory():
    fields = Path('/proc/meminfo').read_text().splitlines()
    return int(next(line.split()[1] for line in fields if line.startswith('MemAvailable:'))) * 1024 if any(
        line.startswith('MemAvailable:') for line in fields
    ) else None


def get(port, path):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        connection.request('GET', path)
        response = connection.getresponse()
        if response.status != 200:
            return response.status, b''
        data = response.read(MAX_HTTP + 1)
        if len(data) > MAX_HTTP:
            return None, b''
        return 200, data
    finally:
        connection.close()


def healthy():
    status, _ = get(int(port), '/health')
    return None if status is None else status == 200


def serving():
    status, data = get(int(port), '/v1/models')
    if status == 200:
        names = json.loads(data)['data']
        return any(isinstance(record, dict) and record.get('id') == model for record in names)
    return None


def workload():
    total = 0
    for service_port in ports:
        status, data = get(service_port, '/metrics')
        if status != 200:
            return None
        for metric in ('num_requests_running', 'num_requests_waiting'):
            pattern = r'^vllm:' + metric + r'(?:\{[^}]*\})?[ \t]+([^ \t\n]+)[ \t]*$'
            samples = [float(value) for value in re.findall(pattern, data.decode('utf-8'), re.MULTILINE)]
            if not samples or any(not math.isfinite(value) or value < 0 or not value.is_integer() for value in samples):
                return None
            total += sum(map(int, samples))
    return total


def checkpoint():
    directory = Path(base)
    if not directory.exists():
        return False, None
    config = directory / 'config.json'
    shards = sorted(directory.glob('*.safetensors'))
    if not config.is_file() or not shards:
        return False, None
    with config.open('rb') as stream:
        config_bytes = stream.read(MAX_HEADER + 1)
    if len(config_bytes) > MAX_HEADER or not isinstance(json.loads(config_bytes), dict):
        return None, None
    digest = hashlib.sha256(config_bytes)
    kinds = set()
    for shard in shards:
        with shard.open('rb') as stream:
            size = int.from_bytes(stream.read(8), 'little')
            if not 0 < size <= MAX_HEADER:
                return None, None
            header = stream.read(size)
            if len(header) != size:
                return None, None
            tensors = json.loads(header)
            rows = [value for name, value in tensors.items() if name != '__metadata__']
            if not rows or max(row['data_offsets'][1] for row in rows) + size + 8 != shard.stat().st_size:
                return None, None
            kinds.update(row['dtype'] for row in rows)
            digest.update(b'\0' + shard.name.encode() + b'\0' + size.to_bytes(8, 'little') + header)
    bf16 = 'BF16' in kinds and kinds <= {'BF16', 'F32', 'I32', 'I64', 'BOOL'}
    return bf16, digest.hexdigest()


def recovery():
    if not shutil.which('systemctl') or not shutil.which('systemd-run'):
        return False
    result = subprocess.run(
        ['systemctl', 'show', '--property=LoadState,ActiveState', '--', unit],
        capture_output=True, text=True, timeout=2, check=False,
    )
    if result.returncode:
        return None
    state = set(result.stdout.splitlines())
    return {'LoadState=loaded', 'ActiveState=active'} <= state


started = datetime.now(timezone.utc).isoformat()
bf16, fingerprint = read_checks(checkpoint) or (None, None)
print(json.dumps({
    'measured_at': started,
    'shared_memory_bytes': read_checks(memory),
    'free_disk_bytes': read_checks(lambda: shutil.disk_usage(work).free),
    'healthy': read_checks(healthy),
    'active_requests': read_checks(workload),
    'nvfp4_model': read_checks(serving),
    'base_fingerprint': fingerprint,
    'bf16_base': bf16,
    'training_tool': shutil.which(trainer) is not None,
    'converter': shutil.which(converter) is not None,
    'recovery': read_checks(recovery),
}))
"""

PROBE_TIMEOUT = 15
MAX_AGE_SECONDS = 60


def _probe(cfg: TrainDoctorConfig) -> tuple[str, dict]:
    remote = shlex.join(
        [
            'python3',
            '-B',
            '-c',
            REMOTE_PROBE,
            cfg.work_dir,
            cfg.bf16_dir,
            str(cfg.decision_port),
            cfg.nvfp4_model,
            cfg.training_tool,
            cfg.converter,
            cfg.recovery_unit,
            *(str(port) for port in cfg.workload_ports),
        ]
    )
    try:
        process = subprocess.run(
            [
                'ssh',
                '-nT',
                '-o',
                'BatchMode=yes',
                '-o',
                'ConnectTimeout=5',
                '-o',
                'StrictHostKeyChecking=yes',
                '-o',
                'UpdateHostKeys=no',
                '-o',
                'ClearAllForwardings=yes',
                '-o',
                'ControlPath=none',
                '--',
                cfg.ssh_host,
                remote,
            ],
            capture_output=True,
            check=False,
            timeout=PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return 'unreachable', {}
    except OSError:
        return 'probe unavailable', {}
    if process.returncode != 0:
        return ('unreachable' if process.returncode == 255 else 'probe failed'), {}
    if len(process.stdout) > 8192:
        return 'invalid report', {}
    try:
        snapshot = json.loads(process.stdout)
    except (ValueError, RecursionError):
        return 'invalid report', {}
    return ('ok', snapshot) if isinstance(snapshot, dict) else ('invalid report', {})


def _check(value: object = None, status: str = 'unknown') -> dict:
    return {'value': value, 'status': status}


def _freshness(value: object) -> dict:
    if isinstance(value, str):
        try:
            measured = datetime.fromisoformat(value)
            if measured.utcoffset() is not None:
                age = (datetime.now(UTC) - measured).total_seconds()
                return _check(measured.isoformat(), 'ok' if -5 <= age <= MAX_AGE_SECONDS else 'stale')
        except (ValueError, OverflowError):
            pass
    return _check()


def _boolean(value: object, negative: str = 'missing') -> dict:
    return _check(value, 'ok' if value else negative) if type(value) is bool else _check()


def _amount(value: Any, minimum: int) -> dict:
    return _check(value, 'ok' if value >= minimum else 'low') if type(value) is int and value >= 0 else _check()


def _busy(value: Any) -> dict:
    return _check(value, 'busy' if value else 'ok') if type(value) is int and value >= 0 else _check()


def _fingerprint(value: Any, expected: str) -> dict:
    if isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value):
        return _check(value, 'ok' if value == expected else 'mismatch')
    return _check()


def report(cfg: TrainDoctorConfig | None) -> dict:
    status, snapshot = _probe(cfg) if cfg else ('unconfigured', {})
    checks = {
        'host': _check('dgx', status),
        'freshness': _freshness(snapshot.get('measured_at')),
        'shared_memory_bytes': _amount(snapshot.get('shared_memory_bytes'), cfg.min_shared_memory_bytes if cfg else 1),
        'free_disk_bytes': _amount(snapshot.get('free_disk_bytes'), cfg.min_free_disk_bytes if cfg else 1),
        'healthy': _boolean(snapshot.get('healthy'), 'failed'),
        'active_requests': _busy(snapshot.get('active_requests')),
        'nvfp4_model': _boolean(snapshot.get('nvfp4_model')),
        'base_fingerprint': _fingerprint(snapshot.get('base_fingerprint'), cfg.bf16_fingerprint if cfg else ''),
        'bf16_base': _boolean(snapshot.get('bf16_base')),
        'training_tool': _boolean(snapshot.get('training_tool')),
        'converter': _boolean(snapshot.get('converter')),
        'recovery': _boolean(snapshot.get('recovery')),
    }
    working = {name for name, check in checks.items() if check['status'] == 'ok'}
    service = {'host', 'freshness', 'healthy', 'nvfp4_model'}
    common = {'host', 'freshness', 'shared_memory_bytes', 'free_disk_bytes', 'active_requests', 'recovery'}
    bf16 = common | service | {'bf16_base', 'base_fingerprint', 'training_tool'}
    nvfp4 = common | service | {'converter'}
    existing = 'healthy' if service <= working else 'unknown'
    if checks['healthy']['status'] == 'failed' and 'freshness' in working:
        existing = 'unhealthy'
    return {
        'host': 'dgx',
        'bf16_training': 'ready' if bf16 <= working else 'not ready',
        'nvfp4_serving': 'ready' if nvfp4 <= working else 'not ready',
        'nvfp4_service': existing,
        'checks': checks,
    }
