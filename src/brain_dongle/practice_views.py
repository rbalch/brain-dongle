"""Navigation between the private practice screens."""

import curses
from collections.abc import Mapping
from typing import Any

from brain_dongle.review_menu import DOWN, ENTER, UP

NAMES = ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')
DESCRIPTIONS = (
    'Review the saved batch.',
    'Inspect collection and missing evidence.',
    'Inspect a saved prompt comparison.',
    'Follow recent practice cases.',
)


class Navigation:
    """Keep each screen alive while routing shared navigation keys."""

    def __init__(self, screens: Mapping[int, Any], start: int, on_switch=None, open_feed=None):
        self.screens = dict(screens)
        self.page = start
        self.menu_index = start
        self.menu_open = False
        self.on_switch = on_switch
        self.open_feed = open_feed
        self.original_tag = screens[0]
        self.external = False

    def switch(self, page):
        previous = self.page
        if self.external and previous == 0:
            self.screens[0] = self.original_tag
            self.external = False
        self.page = page
        if self.on_switch:
            self.on_switch(previous, page)
        self.current.s.clearok(True)

    @property
    def current(self):
        return self.screens[self.page]

    def draw(self) -> None:
        app = self.current
        app.draw()
        renderer = getattr(app, 'renderer', app)
        renderer.h, renderer.w = app.s.getmaxyx()
        if not app.small and not app.popup:
            if isinstance(app, FeedScreen):
                renderer.put(3, 0, '[c] Collect  [v] Menu  [1-4] Switch screens')
            elif self.page != 0:
                renderer.put(2, 2, f'[{self.page + 1}] {NAMES[self.page]}    [v] Menu   [1-4] Switch screens')
            app.s.refresh()
        if not self.menu_open or app.small:
            return
        app = renderer
        width, height = min(app.w - 4, 46), 17
        x, y = (app.w - width) // 2, (app.h - height) // 2
        app.box(y, x, height, width, 'Practice Menu / Switch screen')
        app.put(y + 2, x + 3, 'Press a number to open a screen.')
        for index, name in enumerate(NAMES):
            app.put(y + 4 + index * 2, x + 3, f'[{index + 1}]', app.hotkey)
            app.row(y + 4 + index * 2, x + 7, width - 10, name, index == self.menu_index)
        app.put(y + 13, x + 3, DESCRIPTIONS[self.menu_index], app.gold)
        app.put(y + 15, x + 3, '↑↓ Choose   Enter Open   Esc Back', app.cyan)
        app.s.refresh()

    def key(self, key):
        app = self.current
        if key == curses.KEY_RESIZE:
            app.s.clearok(True)
            return None
        if self.menu_open:
            if key in UP + DOWN:
                self.menu_index = (self.menu_index + (1 if key in DOWN else -1)) % len(NAMES)
            elif key in ENTER:
                self.switch(self.menu_index)
                self.menu_open = False
            elif key in ('\x1b', 'v'):
                self.menu_open = False
                app.s.clearok(True)
            elif key in ('1', '2', '3', '4'):
                self.switch(int(key) - 1)
                self.menu_open = False
            return None
        if app.small or app.popup:
            return app.key(key)
        if self.page == 3 and key in ENTER and self.open_feed:
            review = self.open_feed()
            if review is not None:
                self.screens[0] = review
                self.external = True
                self.switch(0)
            return None
        if self.external and self.page == 0 and key in ('1', '\x1b'):
            self.screens[0] = self.original_tag
            self.external = False
            if key == '\x1b':
                self.switch(3)
            else:
                self.current.s.clearok(True)
            return None
        if key in ('1', '2', '3', '4'):
            self.switch(int(key) - 1)
            return None
        if key == 'v':
            self.menu_index = self.page
            self.menu_open = True
            return None
        if key == '\x1b' and self.page != 0:
            self.switch(0)
            return None
        return app.key(key)


class MissingScreen:
    """Explain how to create data that does not exist yet."""

    popup = ''

    def __init__(self, screen, title, message):
        from types import SimpleNamespace

        from brain_dongle.review_menu import Demo

        self.renderer = Demo(screen, 'review', SimpleNamespace(label_short='Practice'))
        self.s = screen
        self.title = title
        self.message = message
        self.small = False

    def draw(self):
        app = self.renderer
        app.h, app.w = self.s.getmaxyx()
        app.small = self.small = app.h < 22 or app.w < 48
        self.s.erase()
        app.put(2, 2, self.title, app.hotkey)
        app.put(5, 2, self.message)
        self.s.refresh()

    def key(self, key):
        return False if key == 'q' else None


class FeedScreen:
    """Adapt the feed session to the shared screen loop."""

    def __init__(self, cfg, prompt, screen, on_start=None):
        from brain_dongle import practice_watch

        self.session = practice_watch.session(cfg, prompt, screen)
        self.dialog = ''
        self.renderer = None
        self.feed = None
        self.started = False
        self.on_start = on_start
        self.s = screen
        self.small = False

    @property
    def popup(self):
        return self.dialog

    def advance(self, key):
        try:
            self.dialog, self.renderer, self.feed = self.session.send(key)
        except StopIteration:
            return False
        return None

    def draw(self):
        if not self.started:
            self.dialog, self.renderer, self.feed = next(self.session)
            self.started = True
            if self.on_start:
                self.on_start(self.feed)
        else:
            self.advance(None)
        assert self.renderer is not None
        self.renderer.h, self.renderer.w = self.s.getmaxyx()
        self.small = self.renderer.h < 22 or self.renderer.w < 48

    def key(self, key):
        return self.advance(key)

    def close(self):
        self.session.close()


def run(cfg, start, *, batch=None, snapshot=None, days=7, prompt_id=None, predictions=None):
    """Open saved practice data without creating it while switching views."""
    from brain_dongle import db, practice_comparison, practice_coverage, practice_tags, review_menu

    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        if batch is None:
            try:
                batch = practice_tags.Batch(conn, resume=True, limit=5)
            except practice_tags.TagError:
                batch = None
        coverage = practice_coverage.menu_data(practice_coverage.report(conn, cfg, days))
        if snapshot is None:
            row = conn.execute('select id, snapshot from practice_comparisons order by id desc limit 1').fetchone()
            if row:
                snapshot = row[1]
                snapshot['run_id'] = row[0]
                for case in snapshot['cases']:
                    case['stale'] = practice_comparison.stale(conn, case)
        if prompt_id is None:
            row = conn.execute('select id from practice_prompts order by id desc limit 1').fetchone()
            prompt_id = row[0] if row else None

        def screen_main(screen):
            if batch and batch.position < len(batch.ids):
                data, answers, notes, skipped = batch.review_data(
                    predictions if predictions is not None else batch.saved_predictions(cfg.decision_model or '')
                )
                tag = review_menu.SavedReview(
                    screen, data, batch.position, answers, notes, skipped, batch.save, batch.move, batch.undo
                )
            else:
                tag = MissingScreen(screen, 'Tag requests', 'Start a batch with bdongle lab tag --limit 5.')
            source = review_menu.CoverageMenu(screen, 'coverage', coverage)
            source.footer = source.coverage_footer
            compare = (
                review_menu.ComparisonMenu(screen, snapshot)
                if snapshot
                else MissingScreen(screen, 'Compare prompts', 'Run bdongle lab compare OLD NEW first.')
            )
            feed = (
                FeedScreen(cfg, prompt_id, screen)
                if prompt_id is not None
                else MissingScreen(screen, 'Side feed', 'Create a prompt with bdongle lab prompt.')
            )

            def change_skip(write_conn, ident, skipped):
                if not batch or ident not in batch.ids:
                    return None
                locked = write_conn.execute(
                    'select 1 from practice_tag_state where batch_id=%s and generation=%s for update',
                    (batch.id, batch.generation),
                ).fetchone()
                if locked is None:
                    raise practice_tags.TagError('practice review changed in another session; use --resume')
                desired = batch.skipped | {ident} if skipped else batch.skipped - {ident}
                if desired == batch.skipped:
                    return None
                updated = write_conn.execute(
                    'update practice_tag_state set skipped=%s, generation=generation+1 '
                    'where batch_id=%s and generation=%s',
                    (list(desired), batch.id, batch.generation),
                )
                if updated.rowcount != 1:
                    raise practice_tags.TagError('practice review changed in another session; use --resume')

                def committed():
                    batch.skipped = desired
                    batch.generation += 1
                    if isinstance(tag, review_menu.SavedReview):
                        tag.skipped = {i for i, case_id in enumerate(batch.ids) if case_id in desired}

                return committed

            def on_undo(write_conn, ident, reverse):
                if not batch:
                    return None
                row = write_conn.execute(
                    'select was_skipped from practice_feed_batch_tags where batch_id=%s and case_id=%s and revision=%s',
                    (batch.id, ident, reverse),
                ).fetchone()
                return change_skip(write_conn, ident, True) if row and row[0] else None

            def start_feed(state):
                def on_tag(write_conn, ident, revision):
                    if not batch or ident not in batch.ids:
                        return None
                    was_skipped = ident in batch.skipped
                    write_conn.execute(
                        'insert into practice_feed_batch_tags (batch_id, case_id, revision, feed_session_id, was_skipped) '
                        'values (%s, %s, %s, %s, %s)',
                        (batch.id, ident, revision, state.session_id, was_skipped),
                    )
                    return change_skip(write_conn, ident, False)

                state.on_tag, state.on_undo = on_tag, on_undo

            if isinstance(feed, FeedScreen):
                feed.on_start = start_feed

            def sync_batch(session_id=None):
                if batch and isinstance(tag, review_menu.SavedReview):
                    if session_id is None and isinstance(feed, FeedScreen) and feed.feed:
                        session_id = feed.feed.session_id
                    for i, ident in enumerate(batch.ids):
                        row = batch.conn.execute(
                            'select batch_id from practice_tags where case_id=%s order by revision desc limit 1',
                            (ident,),
                        ).fetchone()
                        if not row or row[0] != session_id:
                            continue
                        revision = practice_tags._latest(batch.conn, ident)
                        batch.revisions[i] = revision
                        if revision.answer in practice_tags.ANSWERS:
                            tag.answers[i] = practice_tags.ANSWERS.index(revision.answer)
                        else:
                            tag.answers.pop(i, None)
                        if revision.reason is None:
                            tag.notes.pop(i, None)
                        else:
                            tag.notes[i] = revision.reason

            def switch(previous, current):
                if previous == 3 and current != 3:
                    sync_batch()
                if current == 3 and isinstance(feed, FeedScreen) and feed.feed:
                    feed.feed.refresh()

            if batch and isinstance(tag, review_menu.SavedReview) and isinstance(feed, FeedScreen):

                def undo():
                    from brain_dongle import practice_watch

                    session_id = feed.feed.session_id if feed.feed else None
                    row = batch.conn.execute(
                        """select t.batch_id, t.case_id, t.revision from practice_tags t
                           left join practice_feed_batch_tags l
                             on l.case_id=t.case_id and l.revision=t.revision and l.batch_id=%s
                           where (t.batch_id=%s or t.batch_id=%s or l.batch_id=%s) and t.reverses is null
                           and not exists (select 1 from practice_tags u
                                           where u.case_id=t.case_id and u.reverses=t.revision)
                           order by t.id desc limit 1""",
                        (batch.id, batch.id, session_id, batch.id),
                    ).fetchone()
                    if not row or row[0] == batch.id:
                        return batch.undo()
                    worker = (
                        feed.feed
                        if feed.feed and feed.feed.session_id == row[0]
                        else practice_watch.Feed(batch.conn, batch.prompt_id, cfg.decision_model or '')
                    )
                    worker.session_id = row[0]
                    worker.on_undo = on_undo
                    if not worker.undo((row[1], row[2])):
                        return None
                    sync_batch(row[0])
                    index = tag.index
                    revision = batch.revisions[index]
                    answer = (
                        practice_tags.ANSWERS.index(revision.answer)
                        if revision.answer in practice_tags.ANSWERS
                        else None
                    )
                    return index, answer, revision.reason

                tag.persist_undo = undo
                original_undo = tag.undo

                def undo_and_restore_skips():
                    assert batch is not None
                    original_undo()
                    tag.skipped = {i for i, ident in enumerate(batch.ids) if ident in batch.skipped}

                tag.undo = undo_and_restore_skips

            def open_feed():
                if not isinstance(feed, FeedScreen) or not feed.feed:
                    return None
                selected = feed.feed.selected()
                if selected is None:
                    return None
                context, display = practice_tags.case_display(conn, selected.id, selected.prediction)
                answers = (
                    {0: practice_tags.ANSWERS.index(selected.answer.answer)}
                    if selected.answer.answer in practice_tags.ANSWERS
                    else {}
                )
                notes = {0: selected.answer.reason} if selected.answer.reason is not None else {}

                def save(index, pick, reason, position):
                    nonlocal selected
                    if pick in (0, 1) and feed.feed:
                        feed.feed.tag(selected, practice_tags.ANSWERS[pick], reason)
                        sync_batch()
                        selected = feed.feed.selected() or selected

                class FeedReview(review_menu.SavedReview):
                    def save_and_move(self, pick):
                        result = super().save_and_move(pick)
                        self.popup = ''
                        return result

                return FeedReview(
                    screen,
                    review_menu.SavedData((display,), (context,)),
                    0,
                    answers,
                    notes,
                    set(),
                    save,
                    lambda position: None,
                    None,
                )

            nav = Navigation({0: tag, 1: source, 2: compare, 3: feed}, start, switch, open_feed)
            try:
                while True:
                    nav.draw()
                    try:
                        key = screen.get_wch()
                    except curses.error:
                        continue
                    if nav.key(key) is False:
                        return
            finally:
                if isinstance(feed, FeedScreen):
                    feed.close()

        curses.wrapper(screen_main)
