import json
import os

import pytest
import responses
from sqlalchemy import create_engine, text

from conftest import DB_URI, load
from test_p2 import C1, CUR, _backlinks

CUR3 = 'https://example.org/jk/api/cur-p3'
C31 = 'https://example.org/iiif/p3/canvas/1'
BAD = 'https://example.org/jk/api/bad'


def sql(query, **params):
    engine = create_engine(DB_URI)
    with engine.begin() as conn:
        res = conn.execute(text(query), params)
        rows = [tuple(r) for r in res] if res.returns_rows else None
    engine.dispose()
    return rows


def pending():
    return [json.loads(r[0])['attempts'] for r in sql(
        "SELECT last_activity FROM last_activity_times "
        "WHERE acticity_stream_url LIKE 'retry:%'")]


@pytest.mark.parametrize('response', [
    dict(json={'message': 'gone'}, status=404), dict(body='null'),
    dict(body='<html>'), dict(json={'@id': CUR3, 'selections': []}),
    dict(json={'@id': BAD, 'selections': 5})])
def test_bad_curation_does_not_block_others(tracer, response):
    tracer.rsps.add(responses.GET, BAD, **response)
    acts = [[('Create', BAD)], [('Create', CUR)]]
    tracer.crawl(acts)
    tracer.crawl(acts)
    assert len(_backlinks(tracer.trace(C1)[1])) == 1
    assert pending() == [1]
    assert sql('SELECT count(*) FROM curations') == [(1,)]


def test_failed_update_keeps_entries_and_is_retried(tracer):
    tracer.crawl([[('Create', CUR)]])
    tracer.rsps.upsert(responses.GET, CUR, status=503)
    acts = [[('Create', CUR)], [('Update', CUR)]]
    tracer.crawl(acts)
    assert len(_backlinks(tracer.trace(C1)[1])) == 1
    doc = load('curations/cur_p2.json')
    doc['selections'] = []
    tracer.rsps.upsert(responses.GET, CUR, json=doc)
    tracer.crawl(acts)
    assert _backlinks(tracer.trace(C1)[1]) == []
    assert pending() == []


def test_gives_up_eventually(tracer, monkeypatch):
    monkeypatch.setattr('crawler.MAX_ATTEMPTS', 2)
    tracer.rsps.add(responses.GET, BAD, status=404)
    for _ in range(3):
        tracer.crawl([[('Create', BAD)]])
    assert pending() == []


def test_repeated_create_does_not_duplicate(tracer):
    tracer.crawl([[('Create', CUR)]])
    before = sql('SELECT count(*) FROM curation_elements')
    sql('DELETE FROM last_activity_times')
    tracer.crawl([[('Create', CUR)]])
    assert sql('SELECT count(*) FROM curation_elements') == before


def test_setup_without_create_privilege(tracer):
    """ like a deployment, where the DB user may only read and write """
    from crawler import db_setup
    sql('DROP OWNED BY tracer_rw_test' if sql(
        "SELECT 1 FROM pg_roles WHERE rolname='tracer_rw_test'")
        else "CREATE ROLE tracer_rw_test LOGIN PASSWORD 'x'")
    sql('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
    sql('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public '
        'TO tracer_rw_test')
    from sqlalchemy.engine import make_url
    uri = make_url(DB_URI).set(username='tracer_rw_test', password='x')
    try:
        db_setup(uri).dispose()
    finally:
        sql('DROP OWNED BY tracer_rw_test')
        sql('DROP ROLE tracer_rw_test')


def test_survives_db_restart(tracer):
    tracer.crawl([[('Create', CUR)]])
    assert tracer.trace(C1)[0] == 200
    sql('SELECT pg_terminate_backend(pid) FROM pg_stat_activity '
        'WHERE datname=current_database() AND pid<>pg_backend_pid()')
    assert tracer.trace(C1)[0] == 200


def test_curation_uri_is_escaped(tracer):
    import tracer as tracer_mod
    cur = tracer_mod.build_annotation_container_curation(
        C1, 'm', {'0,0,1,1': ['https://x/"><script>&', 'javascript:alert(1)']},
        'https://t/?canvas=c', 'https://t/')
    chars = _backlinks(cur)[0][1]
    assert chars == ('<a href="https://x/&quot;&gt;&lt;script&gt;&amp;">'
                     'Curation 1</a>')


def test_malformed_region_is_a_client_error(tracer):
    tracer.crawl([[('Create', CUR)]])
    assert tracer.trace(C1, '1,2,x,4')[0] == 400


def test_importing_the_app_does_not_wait_for_the_crawl():
    assert os.environ['TRACER_NO_STARTUP_CRAWL'] == '1'
    import tracer as tracer_mod
    from unittest import mock
    with mock.patch.object(tracer_mod, 'crawl') as crawl, \
            mock.patch.object(tracer_mod, 'BackgroundScheduler') as sched, \
            mock.patch.object(tracer_mod, 'atexit'):
        tracer_mod.start_background_crawling()
    crawl.assert_not_called()
    assert sched().add_job.call_args.kwargs['next_run_time'] is not None
