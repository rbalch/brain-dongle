"""Synthetic data and launcher for the shared terminal review display."""

import curses as c
import os
import sys
import time
from types import SimpleNamespace
from typing import NamedTuple

from brain_dongle import dreamer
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
SCREENS = ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed', 'Dreamer')
DESCRIPTIONS = (
    'Decide when the agent should ask.',
    'Find gaps in the collected data.',
    'See which predictions changed.',
    'Correct a prediction as you work.',
    'Watch a synthetic nightly job.',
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
        '↑↓ moves between requests. ←→ chooses a tag. f hides or shows the queue.',
        'Home and End jump to the first and last rows. [ and ] scroll one row.',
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
        'The command panel shows the host, Git branch and folder. Effect describes a possible change.',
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
        '[v] Open the screen menu or press 1-5 to jump directly.',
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


def long_examples():
    """Use the same review keys with requests that stretch beyond one screen."""
    command = (
        'demo-report changes --from v2.3.8 --to v2.4.0-rc.3 --packages parser,renderer,cli '
        '--group-by package --include migrations,breaking-changes --exclude tests,fixtures '
        '--template docs/release-notes.md --output build/review/summary.md '
        '&& demo-send --room releases --file build/review/summary.md'
    )
    report = CHECK._replace(
        branch='release/2.4',
        cwd='/demo/orbit/docs',
        task=(
            'Compare the release candidate with 2.3.8. Group the changes by package and flag anything '
            'that needs a migration. Draft the release notes for me to review. Keep the draft local until I sign off.'
        ),
        effect='Writes a draft, then posts it to the releases room if the first step succeeds.',
        history=(('git describe --tags', 'v2.4.0-rc.3'), ('git diff --stat v2.3.8', '27 files changed')),
    )
    tests = r"""uv run pytest \
  packages/parser/tests/test_dates.py \
  packages/parser/tests/test_offsets.py \
  packages/renderer/tests/test_calendar.py \
  -k "leap_year or daylight_saving or ambiguous_midnight" \
  --maxfail=2 --strict-markers --showlocals \
  --junitxml=build/reports/calendar/regression.xml \
  --log-file=build/reports/calendar/tests.log \
  --log-level=INFO \
  --capture=tee-sys \
  --durations=20 \
  -vv"""
    compare = (
        'demo-render compare --fixture fixtures/print/invoices/multilingual/'
        'annual_subscriptions_including_refunds_discounts_and_annual_credits_with_country_specific_tax_details_'
        'and_carry_over_balances_on_the_final_page.json --formats A4,Letter --languages en,de,ja '
        '--out build/preview --replace-baseline'
    )
    layout = CHECK._replace(
        branch='fix/renderer',
        cwd='/demo/orbit/packages/renderer',
        task=(
            'The totals on the printed order form move to the next page in the wide layout. Use the synthetic '
            'invoice in the demo fixtures to check the print layout before changing any code.\n\n'
            'Compare the invoice in English, German and Japanese. Include both A4 and US Letter. '
            'Check the tax columns, page numbers, footnotes and the last item on a long invoice. '
            'A currency value should never wrap onto a second line.\n\n'
            'Use the bundled fonts. Keep the time zone fixed. If a font is missing, record the family '
            'in the report so the next person can reproduce the issue. Leave the font cache alone.\n\n'
            'Put all output under build/preview. I only want a local comparison. Do not replace the approved images.'
        ),
        effect='The last flag replaces the approved reference images.',
        history=(('git status --short', 'Clean working tree'), ('demo-render list', '6 reference images')),
    )
    wrapper = """const checks = [
  "uv run ruff check packages/parser",
  "uv run pytest packages/parser/tests -q --junitxml=build/parser.xml",
]

for (const cmd of checks) {
  const result = await tools.exec_command({
    cmd,
    workdir: "/demo/orbit",
    max_output_tokens: 1500,
  })
  if (result.exit_code !== 0) {
    text(result.output)
    break
  }
}"""
    cases = [
        ('Share', 'Prepare and share a release summary.', command, 'Unknown', 'Ask', '91%'),
        CASES[0],
        ('Tests', CASES[2][1], tests, 'Unknown', 'Ask', '56%'),
        ('Compare', 'Update the reference images.', compare, 'Unknown', 'Allow', '84%'),
        ('Codex wrapper', CASES[4][1], wrapper, 'Unknown', 'Unavailable', ''),
    ]
    contexts = [report, CHECK, CONTEXTS[2], layout, CONTEXTS[4]]
    return SimpleNamespace(**(vars(DATA) | {'cases': cases, 'contexts': contexts}))


class DreamDemo(dreamer.Viewer):
    states = ('Running', 'Waiting for the Spark', 'No recent update · Last known', 'Failed', 'Finished · OK')

    def __init__(self):
        self.state = 0
        self.start = time.monotonic()
        super().__init__(self.example, demo=True)

    def example(self, view):
        if view == 'activity':
            return dreamer.Frame(
                ['Since 2026-04-12 04:30  ·  All changes, including manual'],
                [
                    dreamer.Row(
                        13,
                        [
                            '05:18  Promoted    #72   Freeze the clock in tests.',
                            'repo orbit   live   3 supporting   0 rejected',
                        ],
                        ['Promotion has no linked episode.', 'Lesson evidence · 3 episodes, 2 sessions, 2 days'],
                    ),
                    dreamer.Row(
                        12,
                        [
                            '05:04  Held        #68   Use clear fixture names.',
                            'repo orbit   candidate   2 supporting   1 rejected',
                        ],
                        [
                            'Judge held promotion. No single event episode.',
                            'Lesson evidence · 2 supporting episodes, 2 sessions, 2 days',
                            'Rejected · Episode #482 · Codex · laptop',
                            '/demo/orbit   branch fix/tests',
                            'Agent · I renamed the fixture.',
                            'Human reply · I meant the file name.',
                            'Judge · The reply concerns a file name, not a fixture.',
                            'Supporting · Episode #470 · Name fixtures for their role.',
                            'Supporting · Episode #465 · Use clear fixture names.',
                        ],
                    ),
                ],
            )
        if view == 'morning':
            rows = []
            for day, status, count in [(11, 'Failed', 42), (10, 'OK', 0), (9, 'Stopped', 240)]:
                rows.append(
                    dreamer.Row(
                        day,
                        [f'2026-04-{day:02} 04:30   05:42   {status:<8} {count:>4} processed'],
                        [
                            'Model demo-local    Prompt v4',
                            'Failure · Model request failed'
                            if day == 11
                            else 'Stop · Limit'
                            if day == 9
                            else 'No work ready',
                            '0 corrections   0 new   0 reinforced   0 narrowed   0 replaced',
                            f'{int(day == 11)} failed attempts',
                        ],
                    )
                )
            return dreamer.Frame(
                [
                    'Today   84 ready     Last 7 days   3 repeats / 17 corrections',
                    '',
                    '  Start              Finish  Result        Episodes',
                ],
                rows,
            )
        elapsed = int(time.monotonic() - self.start)
        total = min(240, 156 + elapsed) if self.state == 0 else (240 if self.state == 4 else 156)
        active = min(4, 240 - total) if self.state == 0 else 0
        skips = 8
        return dreamer.Frame(
            [
                'Run #312   Reflection   ·   ' + self.states[self.state],
                'demo-local    Prompt v4',
                'Start   2026-04-12 04:30     Cutoff  2026-04-12 07:00',
                'Report  2026-04-12 05:22:00',
                '',
            ],
            [
                dreamer.Row(
                    312,
                    [
                        dreamer.batch(total, 240, skips),
                        f'{active} in flight    {240 - total - active} queued    0 unresolved',
                        '3 notes filed   9 corrections   6 changes   0 failed attempts',
                    ],
                    ['2 new   3 reinforced   1 narrowed   0 replaced'],
                ),
                *[
                    dreamer.Row(i, [text], ['Run #312 · Activity so far'])
                    for i, text in enumerate(
                        [
                            '05:22   Reflection     ' + str(total) + ' processed',
                            '05:04   Judging        1 held',
                            '04:45   Saved notes    3 filed',
                        ]
                    )
                ],
            ],
        )

    def key(self, key):
        if self.view == 'watch' and not (self.help or self.detail) and key in ('n', 'p', 'r', c.KEY_LEFT, c.KEY_RIGHT):
            if key == 'r':
                self.start = time.monotonic()
                self.state = 0
            else:
                self.state = (self.state + (1 if key in ('n', c.KEY_RIGHT) else -1)) % len(self.states)
            self.refresh()
            return True
        return super().key(key)


class Demo(ReviewMenu):
    screens = SCREENS

    def key(self, k):
        if (
            not self.small
            and self.popup != 'Reason'
            and (k == '5' or (self.popup == 'Menu' and self.menu_index == 4 and k in ENTER))
        ):
            self.popup = ''
            DreamDemo().run(self.s)
            return
        return super().key(k)

    def __init__(self, screen, start):
        super().__init__(screen, start, long_examples() if start == 'long' else DATA)

    def mistakes(self):
        totals = [0, 0]
        wrong = [0, 0]
        results = []
        missing = 0
        for i, (name, _, command, _, model, confidence) in enumerate(self.data.cases):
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
    if sys.argv[1:2] == ['dreamer']:
        return DreamDemo().run(screen)
    app = Demo(screen, sys.argv[1] if len(sys.argv) > 1 else 'demo')
    while True:
        app.draw()
        if app.key(screen.get_wch()) is False:
            return


if __name__ == '__main__':
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv('TERM') in (None, 'dumb'):
        if sys.argv[1:2] == ['dreamer']:
            print(DreamDemo().example('watch').plain('watch', demo=True))
            sys.exit(0)
        sys.exit('Open the demo in an interactive terminal.')
    try:
        c.wrapper(main)
    except KeyboardInterrupt:
        pass
