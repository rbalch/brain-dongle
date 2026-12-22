"""Check the project preference commands with temporary inputs."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/preferences.py'


def example(root: Path, day: str, name: str) -> Path:
    folder = root / 'docs/preferences'
    folder.mkdir(parents=True, exist_ok=True)
    key = f'P-{day[5:].replace("-", "")}-{name.lower()}'
    path = folder / f'{key}.md'
    path.write_text(f'---\nid: {key}\ntitle: {name}\ndate: {day}\n---\n- **{key}: {name}** Example.\n')
    return path


def test_preferences(tmp_path):
    example(tmp_path, '2026-01-01', 'Later')
    example(tmp_path, '2025-12-01', 'Earlier')
    (tmp_path / 'docs/preferences/TEMPLATES.md').write_text('Template')
    output = tmp_path / 'build/preferences.md'
    subprocess.run([sys.executable, SCRIPT, '--check'], cwd=tmp_path, check=True)
    assert not output.exists()
    subprocess.run([sys.executable, SCRIPT], cwd=tmp_path, check=True)
    text = output.read_text()
    assert text.index('Earlier') < text.index('Later')
    assert 'Template' not in text


@pytest.mark.parametrize(
    ('before', 'after'),
    [
        ('- **P-0101-small: Small**', '- **P-0101-small: Other**'),
        ('id: P-0101-small', 'id: P-1'),
        ('date: 2026-01-01', 'date: 2026-01-02'),
        ('Example.', 'Example.\n- Second item.'),
        ('title: Small', 'title: Large'),
    ],
)
def test_invalid_preference(tmp_path, before, after):
    path = example(tmp_path, '2026-01-01', 'Small')
    path.write_text(path.read_text().replace(before, after))
    result = subprocess.run(
        [sys.executable, SCRIPT, '--check'], cwd=tmp_path, text=True, capture_output=True, check=False
    )
    assert result.returncode == 1
    assert path.name in result.stderr


def test_duplicate_preference(tmp_path):
    path = example(tmp_path, '2026-01-01', 'Small')
    (path.parent / 'copy.md').write_text(path.read_text())
    result = subprocess.run(
        [sys.executable, SCRIPT, '--check'], cwd=tmp_path, text=True, capture_output=True, check=False
    )
    assert result.returncode == 1
    assert 'copy.md' in result.stderr
