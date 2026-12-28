"""Opt-in local integration test. Uses only id, stratyper_run, stratyper_types
and profiler_metadata.columns (name and stratyper_types) in the audit export.
"""
import asyncio
import json
import os
import uuid
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from opensearchpy import OpenSearch, helpers

import type_aliases as aliases
from api import datasets, search
from column_types import apply_column_types
from patch_semantic_types import execute, preview, rollback_plan
from type_corrections import Drift, PATCH, TYPES, correct

pytestmark = pytest.mark.skipif(not os.getenv("AUDIT_LABELS"), reason="requires local December 24 audit export")


def counts(docs):
    labels = {t for d in docs.values() for t in d.get(TYPES, [])}
    typed = sum(bool(c.get(TYPES)) for d in docs.values() for c in d.get("profiler_metadata", {}).get("columns", []))
    return labels, typed


def test_snapshot(monkeypatch, tmp_path):
    docs = json.loads(Path(os.environ["AUDIT_LABELS"]).read_text())
    vocab, typed = counts(docs)
    assert (len(docs), len(vocab), typed) == (2350, 1043, 43476)
    assert set(aliases.BY_NAME) <= vocab
    coverage = Counter(t for d in docs.values() for t in set(d.get(TYPES, [])))
    preferred = {"Binary Indicator", "Marital Status", "Trip Purpose", "Fuel Type"}
    assert preferred <= set(aliases.BY_NAME)
    for group in aliases.GROUPS:
        candidates = preferred.intersection(group) or group
        assert group[0] == min(candidates, key=lambda t: (-coverage[t], t))
    for edits in PATCH["datasets"].values():
        for edit in edits.values():
            assert set(edit["after"]) <= vocab
    canonical = deepcopy(docs)
    for doc in canonical.values():
        search._clean_result(doc)
    assert len(counts(canonical)[0]) == 991
    assert counts(canonical)[1] == typed

    after = deepcopy(docs)
    changes = [k for k, doc in after.items() if correct(doc)]
    assert set(changes) == set(PATCH["datasets"])
    new_types, new_typed = counts(after)
    assert new_types <= vocab and new_typed == typed
    monkeypatch.setenv("AUCTUS_TYPE_CORRECTIONS", "1")
    for key in changes:
        run = {"run_id": PATCH["run_id"], "datasets": {key: {
            c["name"]: c[TYPES] for c in docs[key]["profiler_metadata"]["columns"] if c.get(TYPES)}}}
        fresh = deepcopy(docs[key])
        assert apply_column_types(fresh, run) and fresh == after[key]
        assert not apply_column_types(fresh, run)

    client = OpenSearch(hosts=[{"host": "127.0.0.1", "port": 19237}], use_ssl=False)
    index = "audit-test-" + uuid.uuid4().hex
    for module in (search, datasets):
        monkeypatch.setattr(module, "get_client", lambda: client)
        monkeypatch.setattr(module, "AUCTUS_INDEX_NAME", index)
    client.indices.create(index=index, body={"settings": {"number_of_replicas": 0}, "mappings": {
        "properties": {TYPES: {"type": "keyword"}, "profiler_metadata": {"properties": {
            "columns": {"type": "nested", "properties": {TYPES: {"type": "keyword"}}}}}}}})
    try:
        helpers.bulk(client, ({"_index": index, "_id": k, "_source": v} for k, v in docs.items()), refresh=True)
        def verify(expected):
            expected_counts = Counter()
            for d in expected.values():
                expected_counts.update({aliases.ALIASES.get(t, t) for t in d.get(TYPES, [])})
            for term in aliases.BY_NAME["US ZIP Code"]:
                page = asyncio.run(search.search(search.SearchQueryRequest(semantic_types=[term], limit=500)))
                assert page["total"] == 492
                assert {r["id"] for r in page["results"]} == {
                    k for k, d in expected.items() if set(d.get(TYPES, [])) & set(aliases.BY_NAME[term])}
                buckets = page["aggregations"]["semantic_types_count"]["buckets"]
                assert len(buckets) == len(expected_counts)
                assert {b["key"]: b["doc_count"] for b in buckets} == expected_counts
                for result in page["results"]:
                    assert "US ZIP Code" in result[TYPES]
                    assert any("US ZIP Code" in c.get(TYPES, []) for c in result["profiler_metadata"]["columns"])
                key = page["results"][0]["id"]
                assert asyncio.run(datasets.get_dataset(key)) == page["results"][0]
            print("visible types", len(expected_counts), "typed columns", counts(expected)[1])

        verify(docs)
        # Compare every accepted query label with the raw union of matching documents.
        for group in aliases.GROUPS:
            ids = {k for k, d in docs.items() if set(d.get(TYPES, [])) & set(group)}
            for label in group:
                response = client.search(index=index, body={
                    "_source": False, "size": len(docs),
                    "query": {"terms": {TYPES: aliases.expand([label])}},
                })
                assert {hit["_id"] for hit in response["hits"]["hits"]} == ids
        plan = preview(client, index)
        assert len(plan["changes"]) == len(changes)
        with pytest.raises(Drift):
            execute(client, index, dict(plan, uuid="rebuilt"), None)
        log = tmp_path / "applied.jsonl"
        with log.open("x") as receipt:
            execute(client, index, plan, receipt)
            execute(client, index, plan, receipt)
        assert len(log.read_text().splitlines()) == len(changes)
        assert not preview(client, index)["changes"]
        assert all(client.get(index=index, id=k)["_source"] == after[k] for k in changes)
        verify(after)
        inverse = rollback_plan(log, index)
        assert inverse["uuid"] == plan["uuid"]
        with (tmp_path / "rollback").open("x") as receipt:
            execute(client, index, inverse, receipt, reverse=True)
            assert all(client.get(index=index, id=k)["_source"] == docs[k] for k in changes)
            with pytest.raises(Drift):
                execute(client, index, plan, receipt)
        verify(docs)
        client.update(index=index, id=changes[0], body={"doc": {TYPES: ["unexpected"]}})
        with pytest.raises(Drift, match="column union"):
            preview(client, index)
    finally:
        client.indices.delete(index=index)
