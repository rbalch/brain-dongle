"""Check project preferences and gather them into a single Markdown file."""

import argparse
import re
from datetime import date
from pathlib import Path

import yaml


def read_preference(path: Path) -> tuple[date, str]:
    text = path.read_text()
    match = re.fullmatch(r'---\n(.+?)\n---\n(.*)', text, re.DOTALL)
    if not match:
        raise ValueError('missing YAML header')
    fields = yaml.safe_load(match[1])
    if not isinstance(fields, dict) or not {'id', 'date', 'title'} <= fields.keys():
        raise ValueError('expected id, date and title')
    day = date.fromisoformat(str(fields['date']))
    title = fields['title']
    if not isinstance(title, str) or not title.strip():
        raise ValueError('expected a title')
    slug = re.sub('[^a-z0-9]+', '-', title.lower()).strip('-')
    if len(slug) > 60 and slug[60] != '-':
        slug = slug[:60].rsplit('-', 1)[0]
    expected = f'P-{day:%m%d}-{slug[:60].rstrip("-")}'
    if not slug or fields['id'] != expected or path.name != f'{expected}.md':
        raise ValueError(f'expected ID and file name {expected}')
    body = match[2].strip()
    if not ' '.join(body.split()).startswith(f'- **{expected}: {title}**'):
        raise ValueError('start with the ID and title in bold')
    for line in body.splitlines()[1:]:
        if not line.startswith('  ') or not line.strip() or line.lstrip().startswith(('- **P-', '* **P-')):
            raise ValueError('use one list item with indented continuation lines')
    return day, body


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='validate without writing the summary')
    args = parser.parse_args()
    entries = []
    for path in sorted(Path('docs/preferences').iterdir()):
        if path.name in {'TEMPLATES.md', '.gitkeep'}:
            continue
        try:
            entries.append(read_preference(path))
        except (ValueError, OSError, yaml.YAMLError) as exc:
            raise SystemExit(f'{path}: {exc}') from exc
    if not args.check:
        output = Path('build/preferences.md')
        output.parent.mkdir(exist_ok=True)
        output.write_text('# Standing preferences\n\n' + '\n'.join(body for _, body in sorted(entries)) + '\n')
        print(f'Wrote {len(entries)} preferences to {output}')


if __name__ == '__main__':
    main()
