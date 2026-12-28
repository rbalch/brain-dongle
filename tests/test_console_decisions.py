from concurrent.futures import ThreadPoolExecutor

import pytest

from brain_dongle.console import ConsoleService
from brain_dongle.db import connect
from tests.conftest import schema_url
from tests.test_console import NOW, OWNER, PERSONAL, TARGET, THREAD, Box, grant


def proposal(db, box):
    service = ConsoleService(db, box=box, now=lambda: NOW)
    grant(service)
    item = service.observe(target=TARGET, thread=THREAD, check='failed', draft='Check this.')
    return service, item['id']


def test_two_screens(db, test_schema):
    box = Box()
    service, key = proposal(db, box)
    phone = PERSONAL | {'thread': '17', 'message': '18'}
    service.bind_prompt(key, 1, **phone)

    def approve(actor):
        with connect(schema_url(test_schema)) as conn:
            ConsoleService(conn, box=box, now=lambda: NOW).decide(key, 1, 'approve', actor=actor)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(approve, [phone, OWNER]))
    assert len(box.sends) == 1
    assert service.detail(key)['state'] == 'received'
    assert len(service.detail(key)['history']) == 1


def test_crash_after_send(db, monkeypatch):
    box = Box()
    service, key = proposal(db, box)

    def crash(**kwargs):
        assert db.info.transaction_status == 0
        assert service.detail(key)['state'] == 'unknown'
        box.sends.append(kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(box, 'deliver', crash)
    with pytest.raises(KeyboardInterrupt):
        service.decide(key, 1, 'approve', actor=OWNER)
    service.decide(key, 1, 'approve', actor=OWNER)
    assert len(box.sends) == 1
    assert service.detail(key)['state'] == 'unknown'


def test_later_needs_fresh_review(db):
    box = Box()
    service, key = proposal(db, box)
    service.decide(key, 1, 'later', actor=OWNER)
    service.decide(key, 1, 'approve', actor=OWNER)
    assert not box.sends
    service.decide(key, 1, 'review', actor=OWNER)
    assert service.detail(key)['revision'] == 2


def test_revoked_during_inspection(db, monkeypatch):
    box = Box()
    service, key = proposal(db, box)

    def revoke(host):
        service.revoke('demo')
        return TARGET

    monkeypatch.setattr(box, 'inspect', revoke)
    service.decide(key, 1, 'approve', actor=OWNER)
    assert not box.sends
