"""Poll approved phone connections while the personal Socket Mode bot runs."""

from contextlib import contextmanager, suppress
from datetime import timedelta
from threading import Event, Thread
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from brain_dongle import db

from . import ConsoleService, phone
from .projects import poll_reviews
from .ssh import SSHBox

INTERVAL = 5
FRESH = timedelta(seconds=30)
ACTIVE = """select id,status,due from console_box
    where state='active' and expires>%s and policy @> '{"connected":true}'
    and policy->>'phone' in ('review','alert') and personal=%s"""


class PollService(ConsoleService):
    def __init__(self, conn, *, personal, **options):
        super().__init__(conn, **options)
        self.personal = personal

    def eligible(self):
        return self.rows(ACTIVE, (self.now(), Jsonb(self.personal)))

    def _claim_read(self, key, scheduled):
        # Check the grant under the same lock as the claim. Release it before SSH.
        with self.conn.transaction():
            if not self.rows(ACTIVE + ' and id=%s for update', (self.now(), Jsonb(self.personal), key)):
                return []
            return super()._claim_read(key, scheduled)


def ready(service, cfg, *, workspace=None):
    """Require a recent poll for this destination. Missing or future timestamps never count."""
    if not cfg.slack_channel or len(cfg.slack_allowed_users) != 1:
        return False
    owner = cfg.slack_allowed_users[0]
    try:
        if workspace is None:
            teams = {
                row['personal'].get('workspace')
                for row in service.boxes()
                if row['state'] == 'active'
                and row['policy'].get('connected')
                and row['personal'].get('channel') == cfg.slack_channel
                and row['personal'].get('user') == owner
            }
            if len(teams) != 1:
                return False
            workspace = teams.pop()
        now = service.now()
        return bool(
            service.rows(
                """select 1 from console_worker where workspace=%s and channel=%s and owner=%s
            and checked>%s and checked<=%s""",
                (workspace, cfg.slack_channel, owner, now - FRESH, now),
            )
        )
    except psycopg.Error:
        return False


def heartbeat(service, instance, healthy):
    if not healthy:
        service.conn.execute('delete from console_worker where instance=%s', (instance,))
        return
    dest = service.personal
    now = service.now()
    service.conn.execute('delete from console_worker where checked<=%s', (now - FRESH,))
    service.conn.execute(
        """insert into console_worker(workspace,channel,owner,instance,checked) values(%s,%s,%s,%s,%s)
        on conflict(workspace,channel,owner) do update set instance=excluded.instance,checked=excluded.checked""",
        (dest['workspace'], dest['channel'], dest['user'], instance, now),
    )


def poll(service, cfg, connected, *, review=None):
    """Poll only connected boxes. A review reader may inspect each successful refresh."""
    if not connected():
        return False
    service.purge()
    for row in service.eligible():
        if not connected():
            return False
        if row['due'] <= service.now() and service.read_box(row['id'], scheduled=True) and review and connected():
            latest = next((r for r in service.eligible() if r['id'] == row['id']), None)
            if latest and latest['status'] == 'ok' and latest['due'] > service.now():
                review(service, row['id'])
    rows = service.eligible()
    live = [row for row in rows if row['status'] == 'ok' and row['due'] > service.now()]
    if live and connected():
        phone.notify_questions(service, cfg, connected_only=True, workspace=service.personal['workspace'])
    return connected() and len(live) == len(rows)


def _clear(cfg, instance):
    # A database outage leaves a stale record for at most FRESH.
    with suppress(psycopg.Error), db.connect(cfg.database_url, connect_timeout=3) as conn:
        conn.execute('delete from console_worker where instance=%s', (instance,))


def _run(cfg, client, stop, review):
    instance = uuid4()
    session = None
    personal = None
    while not stop.wait(INTERVAL):
        try:
            current = client.session_id() if client.is_connected() is True else None
            if current and current != session:
                auth = client.web_client.auth_test()
                if not (auth['user_id'] and auth['bot_id'] and auth['team_id']):
                    raise ValueError('missing bot identity')
                personal = {
                    'workspace': auth['team_id'],
                    'channel': cfg.slack_channel,
                    'user': cfg.slack_allowed_users[0],
                }
                session = current
            if personal is None:
                continue

            def connected(expected=session):
                return not stop.is_set() and client.is_connected() is True and client.session_id() == expected

            with db.connect(cfg.database_url, connect_timeout=3) as conn:
                service = PollService(conn, box=SSHBox(), personal=personal)
                healthy = poll(service, cfg, connected, review=review)
                heartbeat(service, instance, healthy and connected())
        except Exception:  # noqa: BLE001 -- never expose a private exception through the thread logger
            _clear(cfg, instance)
    if personal:
        _clear(cfg, instance)


@contextmanager
def running(cfg, client, *, review=poll_reviews):
    """Keep Slack status/help available even without a single configured console owner."""
    if len(cfg.slack_allowed_users) != 1:
        yield
        return
    stop = Event()
    thread = Thread(target=_run, args=(cfg, client, stop, review), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=4)
