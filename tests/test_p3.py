from test_p2 import _backlinks

CUR2 = 'https://example.org/jk/api/cur-p2'
CUR3 = 'https://example.org/jk/api/cur-p3'
CUR3W = 'https://example.org/jk/api/cur-p3w'
MAN3 = 'https://example.org/iiif/p3/manifest.json'
C31 = 'https://example.org/iiif/p3/canvas/1'


def test_trace_canvas_of_p3_manifest(tracer):
    tracer.crawl([[('Create', CUR3)]])
    status, cur = tracer.trace(C31)
    assert status == 200
    assert cur['selections'][0]['within']['@id'] == MAN3
    assert _backlinks(cur) == [(C31 + '#xywh=100,200,300,400',
                                '<a href="{}">Curation 1</a>'.format(CUR3))]


def test_within_p3_style_object(tracer):
    tracer.crawl([[('Create', CUR3W)]])
    status, cur = tracer.trace(C31)
    assert status == 200
    assert cur['selections'][0]['within']['@id'] == MAN3


def test_same_canvas_via_two_manifests(tracer):
    # CUR3 and CUR3W both cut out canvas/1. Register CUR3W's Manifest under
    # a different URL to simulate a P2 and a P3 Manifest for one Canvas.
    import json
    from conftest import load
    import responses
    alt = load('curations/cur_p3_within_id.json')
    alt['selections'][0]['within'] = {
        '@id': 'https://example.org/iiif/p2-of-p3/manifest.json',
        '@type': 'sc:Manifest'}
    tracer.rsps.upsert(responses.GET, CUR3W, json=alt)
    tracer.crawl([[('Create', CUR3), ('Create', CUR3W)]])
    status, cur = tracer.trace(C31)
    assert status == 200
    chars = ' '.join(c for _, c in _backlinks(cur))
    assert CUR3 in chars and CUR3W in chars


def test_canvas_without_fragment_is_skipped_not_fatal(tracer):
    import responses
    from conftest import load
    doc = load('curations/cur_p3.json')
    doc['selections'][0]['members'].insert(
        0, {'@id': C31, '@type': 'sc:Canvas', 'label': 'whole page'})
    tracer.rsps.upsert(responses.GET, CUR3, json=doc)
    tracer.crawl([[('Create', CUR3)]])
    status, cur = tracer.trace(C31)
    assert status == 200
    assert len(_backlinks(cur)) == 1


def test_mixed_p2_p3(tracer):
    tracer.crawl([[('Create', CUR2), ('Create', CUR3)]])
    assert tracer.trace('https://example.org/iiif/p2/canvas/1')[0] == 200
    assert tracer.trace(C31)[0] == 200


def test_within_names_first_indexed_manifest(tracer):
    # CUR3W is put on the earlier AS page, CUR3 on the later (== "last") page.
    # The crawler walks AS pages backwards from 'last', so CUR3's Create is
    # processed (and its canvas/1 row inserted) before CUR3W's, giving
    # MAN3's canvas row the lower id. `within` must therefore name MAN3, not
    # whichever manifest URI happens to sort first alphabetically.
    import responses
    from sqlalchemy import event
    from conftest import load
    import tracer as tracer_mod
    alt = load('curations/cur_p3_within_id.json')
    alt['selections'][0]['within'] = {
        '@id': 'https://example.org/iiif/p2-of-p3/manifest.json',
        '@type': 'sc:Manifest'}
    tracer.rsps.upsert(responses.GET, CUR3W, json=alt)
    tracer.crawl([[('Create', CUR3W)], [('Create', CUR3)]])

    # With only a handful of rows in `canvases`, PostgreSQL's planner picks
    # a sequential (or bitmap-heap) scan for the lookup by jsonld_id, which
    # happens to come back in insertion order and would mask a missing
    # ORDER BY. Force a plain index scan on the (jsonld_id,
    # manifest_jsonld_id) primary key for this query -- that plan returns
    # rows sorted by manifest_jsonld_id, which is the ordering that actually
    # exposes the bug (and that a larger/production table could pick on its
    # own without any code change here).
    engine = tracer_mod.get_engine()

    def _force_index_scan(dbapi_conn, conn_record):
        dbcur = dbapi_conn.cursor()
        dbcur.execute('SET enable_seqscan = off')
        dbcur.execute('SET enable_bitmapscan = off')
        dbcur.close()

    event.listen(engine, 'connect', _force_index_scan)
    engine.dispose()  # drop pooled connections so the listener above fires
    try:
        status, cur = tracer.trace(C31)
    finally:
        event.remove(engine, 'connect', _force_index_scan)
        engine.dispose()

    assert status == 200
    assert cur['selections'][0]['within']['@id'] == MAN3


def test_non_integer_region_is_skipped_not_fatal(tracer):
    import responses
    from conftest import load
    doc = load('curations/cur_p3.json')
    doc['selections'][0]['members'].append({
        '@id': C31 + '#xywh=percent:10,10,20,20',
        '@type': 'sc:Canvas', 'label': 'percent region'})
    tracer.rsps.upsert(responses.GET, CUR3, json=doc)
    tracer.crawl([[('Create', CUR3)]])
    status, cur = tracer.trace(C31)
    assert status == 200
    assert len(_backlinks(cur)) == 1
