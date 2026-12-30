import json
import os
import pathlib
import sys
import tempfile
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests' / 'fixtures'
sys.path.insert(0, str(ROOT))

DB_URI = os.environ.get('TRACER_TEST_DB_URI')


def _db_name(uri):
    from sqlalchemy.engine import make_url
    return (make_url(uri).database or '').rstrip('/')


_CFG_DIR = pathlib.Path(tempfile.mkdtemp(prefix='tracer-test-'))
os.environ['TRACER_CONFIG'] = str(_CFG_DIR / 'config.ini')
os.environ['TRACER_NO_STARTUP_CRAWL'] = '1'
AS_URL = 'https://example.org/jk/as/collection.json'
(_CFG_DIR / 'config.ini').write_text(
    '[environment]\n'
    'db_uri = {}\n'
    'log_file = {}\n'
    'activity_stream_list = {}\n'.format(
        DB_URI or 'postgresql+psycopg2://x@localhost/none',
        _CFG_DIR / 'log.txt', AS_URL))

import pytest     # noqa: E402
import responses  # noqa: E402


def pytest_configure(config):
    # The tracer fixture TRUNCATEs every table. Refuse to touch anything
    # that does not look like a dedicated test database.
    if DB_URI and not _db_name(DB_URI).endswith('_test'):
        pytest.exit(
            'Refusing to run: TRACER_TEST_DB_URI database "{}" does not '
            'end with "_test". The test suite truncates all tables; point '
            'it at a dedicated test database (e.g. tracer_test).'.format(
                _db_name(DB_URI)), returncode=4)


CURATIONS = {
    'https://example.org/jk/api/cur-p2': 'curations/cur_p2.json',
    'https://example.org/jk/api/cur-p3': 'curations/cur_p3.json',
    'https://example.org/jk/api/cur-p3w': 'curations/cur_p3_within_id.json',
}


def load(rel):
    return json.loads((FIX / rel).read_text())


def make_as_pages(pages):
    # (identical to Canvas-Indexer tests/conftest.py make_as_pages)
    n = len(pages)
    ids = ['https://example.org/jk/as/page{}'.format(i + 1) for i in range(n)]
    coll = load('as/collection.json')
    coll['first']['id'] = ids[0]
    coll['last']['id'] = ids[-1]
    out = []
    for i, acts in enumerate(pages):
        page = {'type': 'OrderedCollectionPage', 'id': ids[i],
                'partOf': AS_URL, 'orderedItems': []}
        if i > 0:
            page['prev'] = {'type': 'OrderedCollectionPage', 'id': ids[i - 1]}
        if i < n - 1:
            page['next'] = {'type': 'OrderedCollectionPage', 'id': ids[i + 1]}
        for j, (atype, cur_id) in enumerate(acts):
            page['orderedItems'].append({
                'id': 'act-{}-{}'.format(i, j), 'type': atype,
                'endTime': '2026-01-0{}T00:00:0{}'.format(i + 1, j),
                'object': {'@id': cur_id, '@type': 'cr:Curation'}})
        out.append(page)
    return coll, out


class Tracer:
    def __init__(self, rsps, client):
        self.rsps = rsps
        self.client = client

    def crawl(self, pages):
        from crawler import crawl
        coll, page_dicts = make_as_pages(pages)
        self.rsps.upsert(responses.GET, AS_URL, json=coll)
        for p in page_dicts:
            self.rsps.upsert(responses.GET, p['id'], json=p)
        crawl()

    def trace(self, canvas, xywh=None):
        qs = {'canvas': canvas}
        if xywh:
            qs['xywh'] = xywh
        resp = self.client.get('/?' + urllib.parse.urlencode(qs))
        return resp.status_code, resp.get_json(silent=True)


@pytest.fixture
def tracer():
    if not DB_URI:
        pytest.skip('TRACER_TEST_DB_URI not set (needs PostGIS)')
    from crawler import db_setup
    from sqlalchemy import text as sqla_text
    engine = db_setup(DB_URI)
    with engine.begin() as conn:
        conn.execute(sqla_text(
            'TRUNCATE curation_elements, canvases, curations, '
            'last_activity_times RESTART IDENTITY CASCADE'))
    engine.dispose()
    import tracer as tracer_mod
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        for url, rel in CURATIONS.items():
            rsps.add(responses.GET, url, json=load(rel))
        yield Tracer(rsps, tracer_mod.app.test_client())
