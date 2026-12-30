import pytest

from api import search

START = {"range": {"temporal_coverage.end": {"gte": "2019-01-01"}}}
END = {"range": {"temporal_coverage.start": {"lte": "2020-12-31"}}}


@pytest.mark.parametrize("words,soft,strict", [
    ("taxi", ["temporal_end"], [START]),
    ("taxi", ["temporal_start"], [END]),
    ("taxi", ["temporal_start", "temporal_end"], []),
    ("taxi", ["temporal"], []),
    ("taxi", [], [START, END]),
    ("", ["temporal"], [START, END]),
])
def test_date_constraints(monkeypatch, words, soft, strict):
    calls = []

    class Client:
        def search(self, body, **kwargs):
            assert "aggs" in body
            calls.append(body["query"]["bool"]["filter"])
            return {"hits": {"total": 1, "hits": []}}

    def candidates(*args):
        calls.append(args[-2])
        return {}

    monkeypatch.setattr(search, "get_client", Client)
    monkeypatch.setattr(search, "_keyword_candidates", candidates)
    monkeypatch.setattr(search, "_semantic_candidates", candidates)
    monkeypatch.setattr(search, "build_query_vector", lambda _: [1.0])
    search.search(search.SearchQueryRequest(
        keywords=words, soft_filters=soft, temporal_start="2019-01-01", temporal_end="2020-12-31"
    ))
    assert calls == [strict] * (3 if words else 1)


def test_only_inferred_boundary_affects_weight():
    old = {"temporal_coverage": {"start": "2010-01-01", "end": "2011-01-01"}}
    assert search._coverage_weight(old, False, start="2019-01-01") == search.OTHER_DATES_WEIGHT
    assert search._coverage_weight(old, False, end="2020-12-31") == 1.0
