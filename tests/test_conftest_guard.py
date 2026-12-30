""" Unit tests for conftest._db_name, the helper that extracts the database
    name from a DB URI so pytest_configure can refuse to run the (table-
    truncating) test suite against anything that isn't a dedicated *_test
    database.

    Regression: the old hand-parser (urlsplit(uri).path.lstrip('/').split(
    '?')[0]) kept a trailing '/' for a URI like ".../tracer_test/", yielding
    'tracer_test/' instead of 'tracer_test' and so wrongly refusing a valid
    *_test database. Use sqlalchemy.engine.make_url(uri).database (as
    Canvas-Indexer and JSONkeeper do) and strip a trailing '/'.
"""

from conftest import _db_name


def test_plain_uri():
    assert _db_name(
        'postgresql+psycopg2://tracer:tracertracer@localhost:55432/'
        'tracer_test') == 'tracer_test'


def test_uri_with_query_string():
    assert _db_name(
        'postgresql+psycopg2://tracer:tracertracer@localhost:55432/'
        'tracer_test?sslmode=require') == 'tracer_test'


def test_uri_with_trailing_slash():
    assert _db_name(
        'postgresql+psycopg2://tracer:tracertracer@localhost:55432/'
        'tracer_test/') == 'tracer_test'


def test_uri_with_trailing_slash_and_query_string():
    assert _db_name(
        'postgresql+psycopg2://tracer:tracertracer@localhost:55432/'
        'tracer_test/?sslmode=require') == 'tracer_test'


def test_non_test_db_name_is_not_mistaken_for_test_db():
    assert _db_name(
        'postgresql+psycopg2://tracer:tracertracer@localhost:55432/'
        'tracer') == 'tracer'
    assert not _db_name(
        'postgresql+psycopg2://tracer:tracertracer@localhost:55432/'
        'tracer').endswith('_test')
