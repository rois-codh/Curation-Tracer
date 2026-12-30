""" Curation Tracer

    A flask web application for IIIF resource usage analytics with regard to
    IIIF Curations.
"""

import atexit
import copy
import datetime
import html
import json
import os
import time
import urllib.parse
import uuid
from config import Cfg
from crawler import crawl, db_all
from collections import OrderedDict
from flask import Flask, request, abort, jsonify
from sqlalchemy import create_engine
from apscheduler.schedulers.background import BackgroundScheduler


_engine = None


def get_engine():
    global _engine
    if _engine is None:
        _engine = create_engine(Cfg().cfg['db_uri'], pool_pre_ping=True)
    return _engine


def start_background_crawling():
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        func=crawl,
        trigger='interval',
        hours=Cfg().cfg['crawl_interval'],
        # once at startup (without keeping requests waiting), then at given
        # interval
        next_run_time=datetime.datetime.now())
    scheduler.start()
    # Shut down the scheduler when exiting the app
    atexit.register(lambda: scheduler.shutdown())


if os.environ.get('TRACER_NO_STARTUP_CRAWL') != '1':
    start_background_crawling()
cfg = Cfg()

app = Flask(__name__)


def query_hash(query_url):
    """ Generate a compact identifier from a query URL. This idenifier is then
        used for @ids of Ranges and Annotations.

        IIIF URI pattern:
            {scheme}://{host}/{prefix}/{identifier}/range/{name}
            {scheme}://{host}/{prefix}/{identifier}/annotation/{name}

        UUIDs are used for {name} and unique for every Range and Annotation.
        (Not handled by this function.)

        The return value of this function is used as {identifier} and
        consistent across one query.

        Example values:
            query_hash('<tracer_instance>/?canvas=<...>&xywh=<...>')
            '4adaf0dc94762893'
    """

    return hex(abs(hash(query_url)))[2:]


def build_annotation_container_curation(
    canvas_uri, containing_manifest_uri, backlinks, query_url, base_url
    ):
    """ Build a curation containing a single canvas that is annotated with
        curation backlinks.
    """

    q_hash = query_hash(query_url)
    cfg = Cfg()
    curation_link_prefix = cfg.cfg['curation_link_prefix']
    if len(curation_link_prefix) > 0:
        use_prefix = True
    else:
        use_prefix = False
    marker_settings = cfg.cfg['marker_settings']

    if base_url[-1] == '/':
        base_url = base_url[:-1]

    cur = OrderedDict()
    cur['@context'] = ['http://iiif.io/api/presentation/2/context.json',
                       ('http://codh.rois.ac.jp/iiif/curation/1/context.js'
                        'on')]
    cur['@type'] = 'cr:Curation'
    cur['@id'] = query_url
    cur['viewingHint'] = 'annotation'
    cur['label'] = 'Tracing Curations for {}'.format(canvas_uri)
    cur['selections'] = []
    sel = OrderedDict()
    sel['@id'] = '{}/trace/{}/range/{}'.format(base_url, q_hash, uuid.uuid1())
    sel['@type'] = 'sc:Range'
    sel['label'] = 'Temporary range for displaying a canvas'
    sel['members'] = []
    mem = OrderedDict()
    mem['@id'] = canvas_uri
    mem['@type'] = 'sc:Canvas'
    mem['label'] = 'Temporary canvas for displaying annotations'
    mem['metadata'] = []
    for xywh, uris in backlinks.items():
        # For every area
        mtd = OrderedDict()
        mtd['label'] = 'Annotation'
        mtd['value'] = []
        # Create a single annotation
        ann = OrderedDict()
        ann['@id'] = '{}/trace/{}/annotation/{}'.format(
            base_url, q_hash, uuid.uuid1()
            )
        ann['@type'] = 'oa:Annotation'
        ann['motivation'] = 'sc:painting'
        ann['on'] = '{}#xywh={}'.format(canvas_uri, xywh)
        ann['resource'] = OrderedDict()
        ann['resource']['@type'] = 'cnt:ContentAsText'
        ann['resource']['format'] = 'text/html'
        # With a list of all backlinks to curations
        backlink_list_chars = ''
        # URIs come from other people's documents and end up in HTML
        uris = [uri for uri in uris
                if uri.startswith(('http://', 'https://'))]
        for i, uri in enumerate(uris):
            if i > 0:
                backlink_list_chars += ',<br>'
            backlink_uri = uri
            if use_prefix:
                backlink_uri = '{}{}'.format(
                    curation_link_prefix,
                    uri
                    )
            backlink_list_chars += '<a href="{}">Curation {}</a>'.format(
                html.escape(backlink_uri), i+1
                )
        ann['resource']['chars'] = backlink_list_chars
        ann['resource']['marker'] = OrderedDict()
        for key, val in marker_settings.items():
            ann['resource']['marker'][key] = val
        mtd['value'].append(copy.deepcopy(ann))
        mem['metadata'].append(copy.deepcopy(mtd))
    sel['members'].append(copy.deepcopy(mem))
    sel['within'] = OrderedDict()
    sel['within']['@id'] = containing_manifest_uri
    sel['within']['@type'] = 'sc:Manifest'
    sel['within']['label'] = 'Temporary manifest for displaying a canvas'
    cur['selections'].append(copy.deepcopy(sel))
    return cur


@app.route('/', methods=['GET'])
def index():
    canvas_uri_raw = request.args.get('canvas')
    area_xywh = request.args.get('xywh')
    if not canvas_uri_raw:
        return abort(400)
    canvas_uri = urllib.parse.unquote(canvas_uri_raw)

    db_engine = get_engine()
    can_db_tpls = db_all(db_engine, '''
        SELECT id, manifest_jsonld_id
        FROM canvases
        WHERE jsonld_id=:can_uri
        ORDER BY id''', can_uri=canvas_uri)
    if not can_db_tpls:
        return abort(404)  # FIXME not there, respond accordingly
    can_ids = [int(r['id']) for r in can_db_tpls]
    can_db_man_jsonld_id = can_db_tpls[0]['manifest_jsonld_id']

    params = {'can_ids': can_ids}
    area_query_insert = ''
    if area_xywh:
        try:
            x, y, w, h = [int(elem) for elem in area_xywh.split(',')]
        except ValueError:
            return abort(400)
        params['wkt'] = ('POLYGON(({x} {y}, {x2} {y}, {x2} {y2}, {x} {y2}, '
                         '{x} {y}))').format(x=x, y=y, x2=x + w, y2=y + h)
        area_query_insert = 'ST_Within(area, ST_GeomFromText(:wkt)) and '
    cur_uris = db_all(db_engine, '''SELECT curations.jsonld_id as uri, areajson
        FROM curations
        JOIN
            (SELECT curation_id, ST_AsGeoJSON(area) as areajson
            FROM curation_elements
            WHERE {} canvas_id = ANY(:can_ids)) as cue
        ON curations.id = cue.curation_id'''.format(area_query_insert),
                      **params)

    backlinks_flat = []
    for row in cur_uris:
        uri = row['uri']
        area = json.loads(row['areajson'])
        backlinks_flat.append([uri, area])
    # backlinks_by_uri = {}
    # for bl in backlinks_flat:
    #     uri, area = bl
    #     if uri not in backlinks_by_uri:
    #         backlinks_by_uri[uri] = {'areas':[]}
    #     backlinks_by_uri[uri]['areas'].append(area)
    backlinks_by_area = {}
    for bl in backlinks_flat:
        uri, area = bl
        coords = area['coordinates'][0]
        if not len(coords) == 5:
            print('unexpected polygon shape (!!!)')  # FIXME problem
        p1, p2, p3, p4, p5 = coords
        xywh = '{},{},{},{}'.format(p1[0], p1[1], p2[0]-p1[0], p3[1]-p1[1])
        if xywh not in backlinks_by_area:
            backlinks_by_area[xywh] = []
        backlinks_by_area[xywh].append(uri)
    display_curation = build_annotation_container_curation(
        canvas_uri,
        can_db_man_jsonld_id,
        backlinks_by_area,
        request.url,
        request.base_url)

    # ret = {
    #     'canvas': canvas_uri,
    #     'curations_backlinks': backlinks_by_area
    #     }

    return jsonify(display_curation)

if __name__ == '__main__':
    app.run(port=Cfg().cfg['port'])
