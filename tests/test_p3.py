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
