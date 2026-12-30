CUR = 'https://example.org/jk/api/cur-p2'
MAN = 'https://example.org/iiif/p2/manifest.json'
C1 = 'https://example.org/iiif/p2/canvas/1'


def _backlinks(cur):
    member = cur['selections'][0]['members'][0]
    return [(ann['on'], ann['resource']['chars'])
            for md in member['metadata'] for ann in md['value']]


def test_trace_whole_canvas(tracer):
    tracer.crawl([[('Create', CUR)]])
    status, cur = tracer.trace(C1, '0,0,2000,3000')
    assert status == 200
    assert cur['@type'] == 'cr:Curation'
    assert cur['selections'][0]['within']['@id'] == MAN
    links = _backlinks(cur)
    assert links == [(C1 + '#xywh=100,200,300,400',
                      '<a href="{}">Curation 1</a>'.format(CUR))]


def test_trace_without_xywh(tracer):
    tracer.crawl([[('Create', CUR)]])
    status, cur = tracer.trace(C1)
    assert status == 200
    assert len(_backlinks(cur)) == 1


def test_area_outside_cutout_has_no_backlinks(tracer):
    tracer.crawl([[('Create', CUR)]])
    status, cur = tracer.trace(C1, '0,0,50,50')
    assert status == 200
    assert _backlinks(cur) == []


def test_unknown_canvas_404(tracer):
    tracer.crawl([[('Create', CUR)]])
    status, _ = tracer.trace('https://example.org/nope')
    assert status == 404


def test_delete(tracer):
    tracer.crawl([[('Create', CUR)]])
    tracer.crawl([[('Create', CUR)], [('Delete', CUR)]])
    status, cur = tracer.trace(C1)
    assert status == 200
    assert _backlinks(cur) == []
