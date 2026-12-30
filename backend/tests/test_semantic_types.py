from copy import deepcopy

import pytest

import type_aliases as aliases
from api import datasets, search
from column_types import apply_column_types
from type_corrections import Drift, PATCH, TYPES, correct


def test_aliases():
    assert len(aliases.GROUPS) == 47
    assert len(aliases.BY_NAME) == 97
    assert len(aliases.ALIASES) == 50
    for group in aliases.GROUPS:
        for t in group:
            assert aliases.expand([t]) == sorted(group)
    assert aliases.expand(["School Code", "unknown"]) == ["School Code", "unknown"]
    for groups in [[["a", "b"], ["b", "c"]], [["a", "a"]], [["a"]]]:
        with pytest.raises(ValueError):
            aliases.alias_index(groups)


def test_search_and_detail(monkeypatch):
    tags = ["Postal Code", "NYC Zip Code", "Year"]
    doc = {"id": "one", "autoddg_search_description": "postal data", TYPES: tags, "profiler_metadata": {"columns": [{"name": "zip", TYPES: tags}]}}
    class Client:
        def search(self, **kwargs):
            body = kwargs["body"]
            assert "autoddg_search_description" not in body["_source"]["excludes"]
            assert body["post_filter"]["terms"][TYPES] == sorted(aliases.BY_NAME["Postal Code"])
            assert "Postal Code" in body["aggs"]["semantic_types_count"]["terms"]["exclude"]
            return {"hits": {"total": 1, "hits": [{"_source": deepcopy(doc)}]}, "aggregations": {
                "semantic_types_count": {"buckets": [{"key": "Year", "doc_count": 1}]},
                "semantic_groups": {"buckets": {"US ZIP Code": {"doc_count": 1}}}}}

        def get(self, **kwargs):
            assert "autoddg_search_description" not in kwargs["_source_excludes"]
            return {"found": True, "_source": deepcopy(doc)}

    monkeypatch.setattr(search, "get_client", Client)
    monkeypatch.setattr(datasets, "get_client", Client)
    result = search.search(search.SearchQueryRequest(semantic_types=["Postal Code"]))
    assert result["aggregations"]["semantic_types_count"]["buckets"][0] == {"key": "US ZIP Code", "doc_count": 1}
    detail = datasets.get_dataset("one")
    assert detail["autoddg_search_description"] == "postal data"
    assert detail == result["results"][0]
    assert detail[TYPES] == detail["profiler_metadata"]["columns"][0][TYPES] == ["US ZIP Code", "Year"]


def example():
    key = "wye7-nyek"
    edit = PATCH["datasets"][key]["permit_start_date"]
    cols = [{"name": "permit_start_date", TYPES: list(edit["before"])}, {"name": "other", TYPES: ["Other"]}]
    return {"id": key, "stratyper_run": PATCH["run_id"], TYPES: sorted(edit["before"] + ["Other"]),
            "profiler_metadata": {"columns": cols}}


def test_patch_round_trip():
    doc = example()
    assert correct(doc)
    assert doc[TYPES] == ["Other", "Permit Issue Date", "Permit Start Date"]
    assert not correct(doc)
    assert correct(doc, reverse=True)
    assert doc == example()


@pytest.mark.parametrize("case", ["run", "duplicate", "labels", "missing"])
def test_drift(case):
    doc = example()
    cols = doc["profiler_metadata"]["columns"]
    if case == "run":
        doc["stratyper_run"] = "later"
    if case == "duplicate":
        cols.append(deepcopy(cols[0]))
    if case == "labels":
        cols[0][TYPES].append("unreviewed")
    if case == "missing":
        cols.pop(0)
    before = deepcopy(doc)
    with pytest.raises(Drift):
        correct(doc)
    assert doc == before


def test_worker(monkeypatch):
    doc = example()
    run = {"run_id": PATCH["run_id"], "datasets": {doc["id"]: {
        c["name"]: list(c[TYPES]) for c in doc["profiler_metadata"]["columns"]}}}
    saved = deepcopy(run)
    monkeypatch.delenv("AUCTUS_TYPE_CORRECTIONS", raising=False)
    assert not apply_column_types(doc, run)
    monkeypatch.setenv("AUCTUS_TYPE_CORRECTIONS", "1")
    assert apply_column_types(doc, run)
    assert not apply_column_types(doc, run)
    assert run == saved
    monkeypatch.setenv("AUCTUS_TYPE_CORRECTIONS", "0")
    assert apply_column_types(doc, run)
    assert doc == example()


@pytest.mark.parametrize("case", ["duplicate", "missing", "edited", "run_changed"])
def test_worker_preserves_drifted_document(monkeypatch, case):
    monkeypatch.setenv("AUCTUS_TYPE_CORRECTIONS", "1")
    doc = example()
    cols = doc["profiler_metadata"]["columns"]
    raw = {c["name"]: list(c[TYPES]) for c in cols}
    run = {"run_id": PATCH["run_id"], "datasets": {doc["id"]: raw}}
    assert correct(doc)
    if case == "duplicate":
        cols.append(deepcopy(cols[0]))
    elif case == "missing":
        cols.pop(0)
    elif case == "edited":
        cols[0][TYPES].append("New label")
    else:
        raw["permit_start_date"].append("New label")
    saved = deepcopy(doc)
    assert not apply_column_types(doc, run)
    assert doc == saved


def test_worker_new_document_without_target_keeps_other_labels(monkeypatch):
    monkeypatch.setenv("AUCTUS_TYPE_CORRECTIONS", "1")
    doc = {"id": "wye7-nyek", "profiler_metadata": {"columns": [{"name": "other"}]}}
    run = {"run_id": PATCH["run_id"], "datasets": {doc["id"]: {"other": ["Other"]}}}
    assert apply_column_types(doc, run)
    assert doc[TYPES] == ["Other"]


def test_ranked_query_expands_alias_on_both_branches(monkeypatch):
    expanded = {"terms": {TYPES: sorted(aliases.BY_NAME["US ZIP Code"])}}
    calls = []

    def candidates(client, query, *args):
        filters = args[-2]
        assert expanded in filters
        calls.append(query)
        return {"a": (1, {"id": "a", TYPES: ["Postal Code"]})}

    class Client:
        def search(self, **kwargs):
            assert kwargs["body"]["post_filter"] == expanded
            return {"hits": {"total": 1}}

    monkeypatch.setattr(search, "get_client", Client)
    monkeypatch.setattr(search, "build_query_vector", lambda _: [1.0])
    monkeypatch.setattr(search, "_keyword_candidates", candidates)
    monkeypatch.setattr(search, "_semantic_candidates", candidates)
    req = search.SearchQueryRequest(keywords="homes", semantic_types=["Postal Code", "US ZIP Code"])
    result = search.search(req)
    assert calls == ["homes", [1.0]]
    assert result["results"][0][TYPES] == ["US ZIP Code"]
