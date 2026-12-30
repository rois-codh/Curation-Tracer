import contextlib
import datetime
import dateutil.parser
import json
import re
import requests
import os
from sqlalchemy import text as sqla_text
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from config import Cfg


TIMEOUT = (10, 60)  # seconds to connect / between received bytes
# retries (one per crawl) before giving up on a curation until its next update
MAX_ATTEMPTS = 28


class CurationUnavailable(Exception):
    pass


@contextlib.contextmanager
def _connection(db):
    """ db is an Engine (own transaction) or a Connection (join its one).
    """

    if isinstance(db, Connection):
        yield db
    else:
        with db.begin() as conn:
            yield conn


def db_run(db, sql, **params):
    with _connection(db) as conn:
        conn.execute(sqla_text(sql), params)


def db_one(db, sql, **params):
    with _connection(db) as conn:
        return conn.execute(sqla_text(sql), params).mappings().first()


def db_all(db, sql, **params):
    with _connection(db) as conn:
        return conn.execute(sqla_text(sql), params).mappings().all()


def requests_retry_session(retries=3, backoff_factor=0.2,
                           status_forcelist=(500, 502, 503, 504),
                           session=None):
    """ Method to use instead of requests.get to allow for retries during the
        crawling process. Ideally the crawler should, outside of this method,
        keep track of resources that could not be dereferenced, and offer some
        kind of way to retry for those resources at a later point in time (e.g.
        the next crawling run.

        Code from and discussion at:
        https://www.peterbe.com/plog/best-practice-with-retries-with-requests
    """

    session = session or requests.Session()
    retry = Retry(
        total=retries,
        read=retries,
        connect=retries,
        backoff_factor=backoff_factor,
        status_forcelist=status_forcelist,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


XYWH_RE = re.compile(r'^\d+,\d+,\d+,\d+$')


def get_attrib_uri(json_dict, attrib):
    """ Get the URI for an attribute.
    """

    url = None
    if type(json_dict.get(attrib)) == str:
        url = json_dict[attrib]
    elif type(json_dict.get(attrib)) == dict:
        if json_dict[attrib].get('id', False):
            url = json_dict[attrib]['id']
        elif json_dict[attrib].get('@id', False):
            url = json_dict[attrib]['@id']
    return url


def get_referenced(json_dict, attrib):
    """ Get a value (of an attribute in a dict) that is not included in its
        entirety but just referenced by a URI or an object with a URI as its
        id. Returns None (and logs why) if it is not a retrievable JSON object.
    """

    url = get_attrib_uri(json_dict, attrib)
    try:
        resp = requests_retry_session().get(url, timeout=TIMEOUT)
        if resp.status_code != 200:
            raise ValueError('HTTP {}'.format(resp.status_code))
        parsed = resp.json()
        if not isinstance(parsed, dict):
            raise ValueError('not a JSON object')
        return parsed
    except Exception as e:
        log('Could not dereference resource at {}. Error {}: {}.'.format(
            url, e.__class__.__name__, e))
        return None


def same_document(uri_a, uri_b):
    """ Compare document URIs, ignoring http/https and a trailing slash. """

    if not isinstance(uri_a, str) or not isinstance(uri_b, str):
        return False
    return (uri_a.split('://', 1)[-1].rstrip('/') ==
            uri_b.split('://', 1)[-1].rstrip('/'))


def fetch_curation(activity):
    cur_uri = get_attrib_uri(activity, 'object')
    log('Retrieving curation {}'.format(cur_uri))
    cur_dict = get_referenced(activity, 'object')
    if cur_dict is None:
        raise CurationUnavailable('could not be retrieved')
    if not same_document(cur_uri, cur_dict.get('@id')):
        # would be indexed under (and could pose as) a different curation
        raise CurationUnavailable('has a different @id: {}'.format(
            cur_dict.get('@id')))
    return cur_dict


def process_activity(activity, db_engine):
    """ Apply one Create/Update/Delete activity completely or (if it raises)
        not at all. Doing so repeatedly has no further effect.
    """

    cur_dict = None
    if activity['type'] != 'Delete':
        cur_dict = fetch_curation(activity)
    with db_engine.begin() as conn:
        process_curation_delete(activity, conn)
        if cur_dict is None:
            return 0
        if cur_dict['@id'] != get_attrib_uri(activity, 'object'):
            deintex_curation(cur_dict['@id'], conn)
        return process_curation_create(cur_dict, conn)


def process_curation_create(cur_dict, db_engine):
    """ Index a cr:Curation.
    """

    new_canvases = 0
    cur_id = cur_dict['@id']
    index_curation(cur_id, db_engine)
    log('Entering ranges')
    for ran in cur_dict.get('selections') or []:
        manifest_id = get_attrib_uri(ran, 'within')
        if not manifest_id:
            log('Skipping range without a manifest')
            continue
        canvases = ran.get('members', []) + ran.get('canvases', [])
        indexed = 0
        for can in canvases:
            can_uri = can if isinstance(can, str) else (
                can.get('@id') or can.get('id'))
            if not can_uri or '#xywh=' not in can_uri:
                log('Skipping canvas without xywh fragment: {}'.format(can_uri))
                continue
            can_id, xywh = can_uri.split('#xywh=', 1)
            if not XYWH_RE.match(xywh):
                log('Skipping canvas with unsupported xywh region: {}'.format(
                    can_uri))
                continue
            index_canvas(can_id, manifest_id, db_engine)
            index_curation_element(cur_id, can_id, manifest_id, xywh, db_engine)
            indexed += 1
        new_canvases += indexed
        log('done')
    return new_canvases


def index_canvas(uri, manifest_uri, db_engine):
    db_run(db_engine, '''
        INSERT INTO canvases(jsonld_id, manifest_jsonld_id)
        VALUES (:cid, :mid)
        ON CONFLICT (jsonld_id, manifest_jsonld_id)
        DO NOTHING''', cid=uri, mid=manifest_uri)


def index_curation(uri, db_engine):
    db_run(db_engine, '''
        INSERT INTO curations(jsonld_id)
        VALUES (:cid)
        ON CONFLICT (jsonld_id)
        DO NOTHING''', cid=uri)


def index_curation_element(cur_id, can_id, manifest_id, xywh, db_engine):
    cur_db_id = db_one(db_engine, '''
        SELECT id
        FROM curations
        WHERE jsonld_id=:cid''', cid=cur_id)['id']
    can_db_id = db_one(db_engine, '''
        SELECT id
        FROM canvases
        WHERE jsonld_id=:cid AND manifest_jsonld_id=:mid''',
                        cid=can_id, mid=manifest_id)['id']
    x, y, w, h = [int(elem) for elem in xywh.split(',')]
    wkt = 'POLYGON(({x} {y}, {x2} {y}, {x2} {y2}, {x} {y2}, {x} {y}))'.format(
        x=x, y=y, x2=x + w, y2=y + h)
    db_run(db_engine, '''INSERT INTO curation_elements(canvas_id, curation_id, area)
        VALUES (:can, :cur, ST_GeomFromText(:wkt))''',
           can=can_db_id, cur=cur_db_id, wkt=wkt)


def deintex_curation(cur_uri, db_engine):
    # get Curation DB ID
    cur_db_row = db_one(db_engine, '''
        SELECT id
        FROM curations
        WHERE jsonld_id=:cid''', cid=cur_uri)
    if cur_db_row:
        cur_db_id = cur_db_row['id']
        # delete Curation elements ("cutouts")
        db_run(db_engine, '''
            DELETE FROM curation_elements
            WHERE curation_id=:cdbid''', cdbid=cur_db_id)
        # delete Curation
        db_run(db_engine, '''
            DELETE FROM curations
            WHERE jsonld_id=:jid''', jid=cur_uri)
        # TODO delete orphaned Canvases


def process_curation_delete(activity, db_engine):
    """ Process a delete activity that has a cr:Curation as its object.
    """

    cur_uri = get_attrib_uri(activity, 'object')
    deintex_curation(cur_uri, db_engine)


# Curations to be retried are kept as additional rows in last_activity_times,
# as the DB user of a deployment may not be allowed to create tables.
RETRY_PREFIX = 'retry:'


def set_pending(activity, attempts, db_engine):
    """ Remember to retry a curation in later crawls (attempts is the number
        of retries so far) or, if attempts is None, forget about it.
    """

    cur_uri = get_attrib_uri(activity, 'object')
    key = RETRY_PREFIX + cur_uri
    with db_engine.begin() as conn:
        db_run(conn, '''
            DELETE FROM last_activity_times
            WHERE acticity_stream_url=:key''', key=key)
        if attempts is None:
            return
        if attempts >= MAX_ATTEMPTS:
            log('Giving up on curation {} until its next update'.format(
                cur_uri))
            return
        db_run(conn, '''
            INSERT INTO last_activity_times(acticity_stream_url, last_activity)
            VALUES (:key, :val)''', key=key, val=json.dumps(
                {'attempts': attempts, 'activity': activity}))


def try_activity(activity, attempts, db_engine):
    """ One bad curation must not keep others from being indexed.
    """

    try:
        new_canvases = process_activity(activity, db_engine)
    except Exception as e:
        log('Could not index curation {}. Error {}: {}.'.format(
            get_attrib_uri(activity, 'object'), e.__class__.__name__, e))
        set_pending(activity, attempts, db_engine)
        return 0
    set_pending(activity, None, db_engine)
    return new_canvases


def retry_pending(rows, db_engine):
    for row in rows:
        # skip what the crawl that just ended has dealt with
        current = db_one(db_engine, '''
            SELECT last_activity
            FROM last_activity_times
            WHERE acticity_stream_url=:key''',
                         key=row['acticity_stream_url'])
        if not current or current['last_activity'] != row['last_activity']:
            continue
        pending = json.loads(row['last_activity'])
        try_activity(pending['activity'], pending['attempts'] + 1, db_engine)


def crawl_single(as_url, db_engine):
    """ Crawl, given a URL to an Activity Stream
    """

    last_activity_db = db_one(db_engine, '''
        SELECT last_activity
        FROM last_activity_times
        WHERE acticity_stream_url=:as_url
        ''', as_url=as_url)

    if not last_activity_db:
        last_activity_time_db = datetime.datetime.fromtimestamp(0)
        log('First time crawling this Activity Stream.')
    else:
        last_activity_time_db = dateutil.parser.parse(
            last_activity_db['last_activity'])
        log('Last cralwed activity at {}.'.format(last_activity_time_db))

    log('Retrieving Activity Stream ({})'.format(as_url))
    try:
        resp = requests.get(as_url, timeout=TIMEOUT)
    except requests.exceptions.RequestException as e:
        msg = 'Could not access Activity Stream. ({})'.format(e)
        log(msg)
        print(msg)
        return
    if resp.status_code != 200:
        msg = ('Could not access Activity Stream. (HTTP {})'
              ).format(resp.status_code)
        log(msg)
        print(msg)
        return

    as_oc = resp.json()
    log('Start iterating over Activity Stream pages')
    as_ocp = get_referenced(as_oc, 'last')
    if as_ocp is None:
        return

    new_canvases = 0
    new_activity = False
    # NOTE: seen_activity_objs is used to prevent processing obsolete
    #       activities. Since we go through the Activity Stream backwards, we
    #       only process the most recent Activity per IIIF doc.
    #       (Not doing so might lead to for example trying to process a Create
    #       for a document for which a Delete was processed just before.)
    seen_activity_objs = []
    last_activity_time_as = None
    # for all AS pages
    while True:
        # for all AC items
        log('going through AS page {}'.format(as_ocp['id']))
        for activity in as_ocp['orderedItems']:
            if activity['type'] in ['Create', 'Update', 'Delete']:
                # Reduce noise
                log('going through {} item {}'.format(activity['type'],
                                                      activity['id']))
            activity_end_time = dateutil.parser.parse(activity['endTime'])
            # if we haven't seen it yet and it's about a Curation
            if activity_end_time > last_activity_time_db and \
                    activity['object']['@type'] == 'cr:Curation' and \
                    activity['object'] not in seen_activity_objs:
                if last_activity_time_as == None:
                    # b/c we're going backwards (i.e. from new to old)
                    last_activity_time_as = activity_end_time
                new_activity = True
                if activity['type'] in ['Create', 'Update', 'Delete']:
                    log(activity['type'])
                    new_canvases += try_activity(activity, 0, db_engine)
                seen_activity_objs.append(activity['object'])
            else:
                if activity['type'] in ['Create', 'Update', 'Delete']:
                    # Reduce noise
                    log('skipping')

        if not as_ocp.get('prev', False):
            break
        as_ocp = get_referenced(as_ocp, 'prev')
        if as_ocp is None:
            # nothing is persisted, so the next crawl starts over
            return

    if last_activity_time_as == None:
        last_activity_time_as = last_activity_time_db
    # persist crawl log
    if not last_activity_db:
        last_activity_update = '''
            INSERT INTO last_activity_times(acticity_stream_url, last_activity)
            VALUES (:as_url, :new_time)'''
    else:
        last_activity_update = '''
            UPDATE last_activity_times
            SET last_activity=:new_time
            WHERE acticity_stream_url=:as_url
            '''

    db_run(db_engine, last_activity_update,
           new_time=last_activity_time_as.isoformat(), as_url=as_url)

    if new_activity:
        pass
        # foo
    else:
        pass
        # bar


def db_setup(uri):
    """ Setup DB
    """

    db_engine = create_engine(uri, pool_pre_ping=True)

    create_canvases_table = '''
        CREATE TABLE IF NOT EXISTS canvases (
          id SERIAL UNIQUE,
          jsonld_id TEXT,
          manifest_jsonld_id TEXT,
          PRIMARY KEY(jsonld_id, manifest_jsonld_id)
        );'''
    create_curations_table = '''
        CREATE TABLE IF NOT EXISTS curations (
          id SERIAL UNIQUE,
          jsonld_id TEXT PRIMARY KEY
        );'''
    create_curation_elements_table = '''
        CREATE TABLE IF NOT EXISTS curation_elements (
          id SERIAL PRIMARY KEY,
          canvas_id INTEGER REFERENCES canvases(id),
          curation_id INTEGER REFERENCES curations(id),
          area GEOMETRY(Polygon)
        );'''
    create_last_activities_table = '''
        CREATE TABLE IF NOT EXISTS last_activity_times (
          acticity_stream_url TEXT PRIMARY KEY,
          last_activity TEXT -- ISO format UTC time
        );'''

    # PostgreSQL requires the CREATE privilege on the schema for CREATE TABLE
    # IF NOT EXISTS even if the table exists, so look first.
    existing = inspect(db_engine).get_table_names()
    for name, create_table in [
            ('canvases', create_canvases_table),
            ('curations', create_curations_table),
            ('curation_elements', create_curation_elements_table),
            ('last_activity_times', create_last_activities_table)]:
        if name not in existing:
            db_run(db_engine, create_table)
    return db_engine


def log(msg):
    """ Write a log message.
    """

    cfg = Cfg()
    timestamp = str(datetime.datetime.now()).split('.')[0]
    fn = cfg.cfg['log_file']
    # make /dev/stdout usable as log file
    # https://www.bugs.python.org/issue27805
    # side note: stat.S_ISCHR(os.stat(fn).st_mode) doesn't seem to work in an
    #            alpine linux docker container running canvas indexer with
    #            gunicorn although manually executing it on a python shell in
    #            the container works
    if fn == '/dev/stdout':
        mode = 'w'
    else:
        mode = 'a'
    with open(fn, mode) as f:
        f.write('[{}]   {}\n'.format(timestamp, msg))


def crawl():
    """ Crawl all the Activity Streams.
    """

    cfg = Cfg()
    activity_stream_urls = cfg.cfg['activity_stream_list']
    db_engine = db_setup(cfg.cfg['db_uri'])

    log('- - - - - - - - - - START - - - - - - - - - -')
    log('Going through {} activity stream(s).'.format(len(activity_stream_urls)))

    pending = db_all(db_engine, '''
        SELECT acticity_stream_url, last_activity
        FROM last_activity_times
        WHERE acticity_stream_url LIKE :patt''', patt=RETRY_PREFIX + '%')
    try:
        for url in activity_stream_urls:
            crawl_single(url, db_engine)
        retry_pending(pending, db_engine)
    finally:
        db_engine.dispose()

    log('- - - - - - - - - - END - - - - - - - - - -')


if __name__ == '__main__':
    crawl()
