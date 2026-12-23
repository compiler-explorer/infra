import datetime

from lib.cli.library_stats import library_usage_query


def test_query_reads_only_the_months_it_needs():
    query = library_usage_query(datetime.date(2026, 12, 31))
    assert "(year=2026 and month=11)" in query
    assert "month=10" not in query
    assert "time >= '2026-12-01'" in query


def test_query_spans_a_year_boundary():
    query = library_usage_query(datetime.date(2027, 1, 5))
    assert "(year=2026 and month=11) or (year=2027 and month=0)" in query
    assert "time >= '2026-12-06'" in query


def test_query_includes_a_february_in_the_middle():
    query = library_usage_query(datetime.date(2027, 3, 2))
    assert "month=0) or (year=2027 and month=1) or (year=2027 and month=2)" in query
