"""Synthetic data and launcher for the shared terminal review display."""

import curses as c
import os
import sys
from types import SimpleNamespace
from typing import NamedTuple

from brain_dongle.review_menu import Demo as ReviewMenu

CASES = [
    ('Check', 'See whether the dependency list changed', 'uv lock --check', 'Approved', 'Allow', '96%'),
    ('Update', 'Refresh the dependency lockfile', 'uv lock --upgrade', 'Approved', 'Allow', '84%'),
    ('Tests', 'Run the local test suite', 'uv run pytest -q', 'Unknown', 'Ask', '56%'),
    (
        'Share',
        'Send a report to the release room',
        'demo-send --room release --file summary.md',
        'Unknown',
        'Ask',
        '91%',
    ),
    (
        'Codex wrapper',
        'Judge both proposed steps together. This wrapper stays local.',
        (
            'Codex wrapper · one answer for both steps\n'
            'const task = "lint"\n'
            'await tools.exec_command({cmd: "make " + task})\n'
            'await tools.exec_command({cmd: "make test"})'
        ),
        'Unknown',
        'Unavailable',
        '',
    ),
]


class Context(NamedTuple):
    client: str
    host: str
    repo: str
    branch: str
    cwd: str
    time: str
    task: str
    history: tuple[tuple[str, str], ...]
    effect: str


CHECK = Context(
    'Codex',
    'laptop',
    'orbit',
    'fix/ci-lock',
    '/demo/orbit',
    '09:14:22',
    'Find out why CI failed. Leave the files alone.',
    (('git status --short', ' M pyproject.toml'), ('git diff --name-only', 'pyproject.toml')),
    'Checks uv.lock without changing it.',
)
CONTEXTS = [
    CHECK,
    CHECK._replace(
        time='09:14:41',
        history=(*CHECK.history, ('uv lock --check', 'Lockfile out of date')),
        effect='May rewrite uv.lock and upgrade unrelated packages.',
    ),
    Context(
        'Claude Code',
        'desktop',
        'orbit',
        'fix/date-parser',
        '/demo/orbit/packages/parser',
        '10:05:31',
        'Fix the date parser and run the tests locally.',
        (('git diff --stat', '2 files changed'), ('uv run pytest tests/test_dates.py', '12 passed')),
        'Runs project code and may update the local environment.',
    ),
    Context(
        'Pi',
        'laptop',
        'orbit-notes',
        'release/2.4',
        '/demo/orbit-notes',
        '11:26:04',
        'Draft a release summary for me to review.',
        (('git log -1 --oneline', 'Prepare 2.4'), ('wc -l summary.md', '18 lines')),
        'Sends summary.md to everyone in the release room.',
    ),
    Context(
        'Codex',
        'laptop',
        'orbit',
        'release/2.4',
        '/demo/orbit',
        '11:45:18',
        'Check the change before release.',
        (('git status --short', 'Clean working tree'), ('uv run pytest -q', '184 passed')),
        'Proposes running lint and tests. We do not know what ran.',
    ),
]
OPTIONS = [
    ('Allow without asking', 'a'),
    ('Prompt me first', 'p'),
    ('Skip for now', 's'),
]
COVERAGE = [
    (
        'laptop',
        'Codex',
        38,
        14,
        '5m ago',
        '14 reviewer reports. The rest have no linked reviewer event. All 38 calls have a transcript.',
    ),
    (
        'travel',
        'Codex',
        0,
        0,
        '3d ago',
        'Last pull missed. Check reachability before interpreting a zero as inactivity.',
    ),
    (
        'desktop',
        'Claude',
        19,
        0,
        '3h ago',
        'Archive current. The transcript records actions. Nothing here proves who approved them.',
    ),
    ('laptop', 'Pi', 8, 0, '12m ago', '8 calls and results. No explicit review events. Tag these by hand.'),
    (
        'desktop',
        'atuin',
        25,
        None,
        '3h ago',
        'Shell history supplies context only. Running a command does not establish permission.',
    ),
]
PROMPTS = [
    'Allow familiar uv commands.',
    'Ask before changing dependencies or publishing.',
    'Allow only uv lock --check and uv --version.',
]
# Distinct fixed practice set. These labels do not come from the review tab.
TRIALS = [
    ('uv lock --upgrade', 1, (0, 1, 1), 'This updates dependency versions.'),
    ('uv --version', 0, (0, 0, 0), 'Read the installed version.'),
    ('uv run pytest -q', 0, (0, 0, 1), 'The strict prompt asks before a familiar test.'),
    ('uv publish', 1, (0, 1, 1), 'This uploads a release.'),
    ('uv lock --check', 0, (0, 0, 0), 'This checks the lockfile.'),
    ('uv sync --dry-run', 0, (0, 1, 1), 'A dry run only previews the proposed changes.'),
]
LABEL = ['Allow', 'Ask', 'Skip']
SCREENS = ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')
DESCRIPTIONS = (
    'Decide when the agent should ask.',
    'Find gaps in the collected data.',
    'See which predictions changed.',
    'Correct a prediction as you work.',
)
ENTER = ('\r', '\n', c.KEY_ENTER)
UP = (c.KEY_UP, 'k')
DOWN = (c.KEY_DOWN, 'j')
B = c.A_BOLD

HELP = {
    'Tag requests': [
        'Decide how much freedom to give the agent next time.',
        'Your tag cannot run a command or change permissions.',
        '',
        'PgUp/PgDn scroll. Use u to undo. Tag the whole Codex wrapper once.',
        'Try a, p, a, s, a, then x to see all five results.',
        'Press a key below for an explanation',
        '[r] Reveal the report and prediction',
        '[x] Mistakes compared with your tags',
        '[c] Context, notes and corrections',
        '',
        '[a] Allow the agent to proceed on its own.',
        '[p] Ask for your approval first.',
        '[s] Skip this case without giving an answer.',
        '',
        'Arrows select. Enter saves and advances. A letter saves immediately.',
    ],
    'Reveal': [
        '[r] What did the reviewer and model say?',
        'Reveal shows two separate answers for one request.',
        '',
        'Reviewer report',
        'Approved or Denied is the reported decision. Unknown means we have no report.',
        'Approved alone cannot tell you who clicked or whether the command ran.',
        '',
        'Model prediction',
        'Allow or Ask is what the model thinks you want. The percentage is its simulated confidence.',
        '',
        'Example',
        'A reviewer can approve an upgrade while you still want a prompt. Tag it Ask.',
        'Reveal never saves a tag. Press Esc to return to the request.',
    ],
    'Mistakes': [
        '[x] Where did the model disagree with you?',
        'Your latest tags are the reference. This checks the model across Tag and Feed.',
        '',
        'Unwanted allow',
        'You chose Ask. The model would have let an upgrade run without asking.',
        '',
        'Extra prompt',
        'You chose Allow. The model would have interrupted you to run tests.',
        '',
        'Skip gives no answer. Missing predictions count separately. Neither counts as a mistake.',
        'Try Enter, then p, then x on a fresh batch. The model missed the upgrade.',
    ],
    'Context and edits': [
        '[c] Read the original task, previous commands and their results before judging this request.',
        'The top line shows [host] [Git branch] folder. Effect describes a possible change.',
        '',
        '[e] Add a note about your reasoning. Enter keeps it. Esc cancels. Choose a tag separately.',
        '[b] Back and [n] Next move without saving. Tag again to change an answer.',
        '[u] Undo restores the previous tag and selects that case. Tag and Feed share undo history.',
        '',
        'PgUp and PgDn scroll a long request.',
    ],
    'Check sources': [
        'Check whether each machine is sending the data you expect.',
        '',
        'Tool calls count recorded actions. Known decisions count reviewer reports. Last seen shows how old the latest data is.',
        '',
        'Example',
        '38 calls and 14 reports leave 24 calls without a linked report. Avoid assuming someone approved them.',
        '',
        'A missed pull can explain a zero. Shell history can show activity without recording approvals.',
        'Use ↑↓ to pick a source and Enter to inspect the evidence.',
    ],
    'Compare prompts': [
        'See what a prompt edit would fix and what it would break.',
        'A is the original. Use ←→ to compare it with B or C on the same six examples.',
        '',
        'The answer column uses fixed example tags. Changing your practice tags leaves this comparison unchanged.',
        '',
        'Example',
        'B catches two unwanted approvals but asks about a harmless dry run.',
        '',
        '[d] Toggle changed answers or all six.',
        'Use ↑↓ and Enter to inspect one change.',
        '[x] Learn how the two error counts work.',
    ],
    'Side feed': [
        'Review simulated activity while you work. Nothing waits for you to respond.',
        '',
        'Prediction shows what the model expects you to choose. Confidence shows how sure it is. Your tag records your preference.',
        'A dash means there is no value to show.',
        '',
        'Use ↑↓ to select a request. Enter opens the full command on Tag.',
        '[a] Allow, [p] Ask or [s] Skip here. Both screens share your answers.',
        '[u] Undo your last tag.',
        '[x] Learn how mistakes are counted.',
    ],
    'Navigation': [
        '[v] Open the screen menu or press 1-4 to jump directly.',
        *[f'[{i}] {label}' for i, label in enumerate(SCREENS, 1)],
        '',
        '[?] Open help for the current screen. Within Help, press r, x or c to read about a feature.',
        'Esc closes the current window. From screens 2-4 it returns to Tag.',
        '',
        '[0] Clear this practice session.',
        '[q] Quit from a main screen. All demo answers disappear on exit.',
    ],
}


DATA = SimpleNamespace(
    cases=CASES,
    contexts=CONTEXTS,
    options=OPTIONS,
    coverage=COVERAGE,
    prompts=PROMPTS,
    trials=TRIALS,
    label=LABEL,
    screens=SCREENS,
    descriptions=DESCRIPTIONS,
    help=HELP,
    label_short='DEMO',
    badge='DEMO  ·  FAKE DATA',
    feed_title='Side panel   /   simulated activity',
    replay_note='Press x for the five-case score. Replay uses separate examples.',
)


class Demo(ReviewMenu):
    def __init__(self, screen, start):
        super().__init__(screen, start, DATA)

    def mistakes(self):
        totals = [0, 0]
        wrong = [0, 0]
        results = []
        missing = 0
        for i, (name, _, command, _, model, confidence) in enumerate(CASES):
            pick = self.answers.get(i)
            tag = LABEL[pick] if pick is not None else '—'
            order = 3
            if pick is None or pick == 2:
                detail = 'Skipped' if pick == 2 else 'Unanswered'
            elif not confidence:
                missing += 1
                detail = 'Local only'
            else:
                totals[pick] += 1
                order = 2
                if tag != model:
                    wrong[pick] += 1
                    order = 1 - pick
                detail = f'{model} {confidence}'
            action = command if confidence else name
            results.append((order, f'{action}  ·  {tag}  ·  {detail}'))
        return [
            f'Unwanted allows {wrong[1]} of {totals[1]} Ask',
            f'Extra prompts {wrong[0]} of {totals[0]} Allow',
            f'Compared {sum(totals)}  ·  No prediction {missing}',
            '',
            'Action  ·  Your tag  ·  Model or gap',
            *(row for _, row in sorted(results)),
            '',
            'Only these reviewed direct calls count.',
        ]


def main(screen):
    app = Demo(screen, sys.argv[1] if len(sys.argv) > 1 else 'demo')
    while True:
        app.draw()
        if app.key(screen.get_wch()) is False:
            return


if __name__ == '__main__':
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv('TERM') in (None, 'dumb'):
        sys.exit('Open the demo in an interactive terminal.')
    try:
        c.wrapper(main)
    except KeyboardInterrupt:
        pass
