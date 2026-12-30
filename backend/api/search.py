"""backend.api.search

Provides a FastAPI router with an endpoint to search datasets using OpenSearch.
Supports optional vector search via sentence-transformers when available.

This module exposes `router` with a POST `/api/v1/search` endpoint that
accepts a `SearchQueryRequest` payload and returns search results, totals,
and aggregations.
"""

from typing import List, Optional
import os
import threading
from functools import lru_cache
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from providers import add_dataset_links
from storage.opensearch_client import (
    AUCTUS_INDEX_NAME,
    DEFAULT_DESCRIPTION_SOURCE,
    EMBEDDING_MODEL_NAME,
    description_fields_for,
)

try:
    from opensearchpy import OpenSearch, exceptions as os_exceptions
    from opensearchpy import helpers
except Exception:  # pragma: no cover - runtime
    OpenSearch = None
    helpers = None

try:
    from sentence_transformers import SentenceTransformer
except Exception:  # pragma: no cover - runtime
    SentenceTransformer = None

from api.rerank import rerank
from api.search_words import search_words

router = APIRouter()


# Searches run in threads (see search()). One at a time loads and uses the shared
# model: its tokenizer can't be used by two threads at once, and embedding a query
# takes milliseconds.
_model_lock = threading.Lock()


@lru_cache(maxsize=1)
def get_embedding_model():
    if SentenceTransformer is None:
        raise RuntimeError("sentence-transformers not available")
    return SentenceTransformer(EMBEDDING_MODEL_NAME)


class SearchQueryRequest(BaseModel):
    keywords: Optional[str] = None
    source: Optional[List[str]] = None
    types: Optional[List[str]] = None
    # Semantic types of columns (StraTyper, see column_types.py): datasets with a
    # column of any of these types.
    semantic_types: Optional[List[str]] = None
    temporal_start: Optional[str] = None
    temporal_end: Optional[str] = None
    bbox: Optional[List[float]] = None  # [min_lon, min_lat, max_lon, max_lat]
    # Filters read from the question ("bbox", "temporal_start", "temporal_end") rather than set by the
    # user: datasets whose location or dates aren't known stay, ranked lower, and so
    # do datasets with other dates ("the last 10 years" shouldn't hide the one
    # dataset on the topic because it stops in 2014). Most datasets have no known
    # location, so filtering them out hides good matches.
    soft_filters: Optional[List[str]] = None
    # The question as asked, for the LLM steps: search words added to the query
    # (search_words.py) and the order of the top results (rerank.py). Without it,
    # only the keywords are searched and the search engine's order is kept.
    question: Optional[str] = None
    limit: int = 10
    offset: int = 0
    # Which description the BM25 part targets: original / ufd / sfd. The kNN part
    # doesn't follow it (the dataset_vector is embedded from the title, AutoDDG
    # description, category/tags and original description at ingest time), and the
    # BM25 part also searches category, tags and column names, so for a clean description-only
    # retrieval comparison use the pure-BM25 /search endpoint.
    # "sfd" (AutoDDG's search description) by default: it ranks better than the
    # portal's own description.
    description_source: Optional[str] = "sfd"


def get_client():
    if OpenSearch is None:
        raise RuntimeError("opensearch-py not available")

    host = os.getenv("OPENSEARCH_HOST", "localhost")
    port = int(os.getenv("OPENSEARCH_PORT", "9200"))
    user = os.getenv("OPENSEARCH_USER") or os.getenv("OPENSEARCH_USERNAME")
    password = os.getenv("OPENSEARCH_PASS") or os.getenv("OPENSEARCH_PASSWORD")

    conn_kwargs = {
        "hosts": [{"host": host, "port": port}],
        "use_ssl": False,
        "verify_certs": False,
        "ssl_show_warn": False,
    }
    if user and password:
        conn_kwargs["http_auth"] = (user, password)

    return OpenSearch(**conn_kwargs)


def build_query_vector(keywords: str) -> List[float]:
    with _model_lock:
        model = get_embedding_model()
        # Unit length, like the stored dataset vectors, so dot product = cosine.
        vector = model.encode([keywords], convert_to_numpy=True, normalize_embeddings=True)[0]
    try:
        return vector.tolist()
    except Exception:
        return [float(x) for x in vector]


# ---------------------------------------------------------------------------
# Hybrid search: keyword (BM25) + semantic (k-NN), combined here
# ---------------------------------------------------------------------------
#
# The two parts run as separate queries and are combined in the backend rather
# than with OpenSearch's `hybrid` query: in OpenSearch 2.13 that query only
# offers per-query normalization (min-max), which makes the closest dataset
# score 1.0 even for a nonsense query, so weak semantic matches could not be
# cut off.

# Semantic matches below this cosine similarity are dropped. Measured with
# all-MiniLM-L6-v2 on the catalog: relevant matches score about 0.22-0.6
# ("pandemic" -> COVID-19 testing 0.23), nonsense at most ~0.12 ("asdf",
# "xqzv blorf") and unrelated topics ~0.04 ("medieval poetry").
SEMANTIC_MIN_SIMILARITY = float(os.getenv("SEMANTIC_MIN_SIMILARITY", "0.2"))
# How much each part counts in the combined score (each part is first scaled to
# 0-1 by dividing by its best score for the query).
KEYWORD_WEIGHT = 0.3
SEMANTIC_WEIGHT = 0.7
# Searched by the keyword part besides the title and the chosen description:
# the portal's category and tags, and the column names.
KEYWORD_EXTRA_FIELDS = ["category", "tags", "profiler_metadata.attribute_keywords"]
# Typo tolerance: query words of 6-8 letters may differ by one edit ("salries"
# -> "salaries"), longer words by two ("restaraunt" -> "restaurant"); shorter
# words must match exactly, since one edit turns them into other words ("flood"
# -> "food"). Fuzzy matches count half, so exact matches rank first.
FUZZINESS = "AUTO:6,9"
FUZZY_BOOST = 0.5
# Words of the query a dataset must have to count in "Found N datasets": both of
# two, three of four. With one, "leading causes of death" found the whole catalog
# (every description has "of"). The order of the results doesn't use this.
COUNT_WORDS_NEEDED = "2<75%"
UNKNOWN_PLACE_WEIGHT = 0.8
UNKNOWN_DATES_WEIGHT = 0.9
OTHER_DATES_WEIGHT = 0.85
# Candidates fetched from each part (at least offset + limit).
CANDIDATES = 100
# Never sent to clients: the embedding (384 floats), the column plots, and the
# search-focused description, which is only there to be searched (it was about 70%
# of a page of results).
SOURCE_EXCLUDES = ["dataset_vector", "profiler_metadata.columns.plot", "autoddg_search_description"]

# Engines whose k-NN search applies filters while searching (OpenSearch 2.x).
_ENGINES_WITH_KNN_FILTER = {"lucene", "faiss"}
_vector_methods: dict[str, tuple[str, str]] = {}


def _vector_method(client, index: str) -> tuple[str, str]:
    """(engine, space_type) of the index's `dataset_vector`, cached per index.

    Indexes created before the switch to Lucene/cosine still use nmslib/l2
    until they are recreated, so the search adapts to each index.
    """
    if index not in _vector_methods:
        engine, space = "nmslib", "l2"
        try:
            mapping = client.indices.get_mapping(index=index)
            props = next(iter(mapping.values()))["mappings"]["properties"]
            method = props["dataset_vector"].get("method", {})
            engine = method.get("engine", engine)
            space = method.get("space_type", space)
        except Exception:
            pass  # assume the old default; don't cache, try again next time
        else:
            _vector_methods[index] = (engine, space)
        return engine, space
    return _vector_methods[index]


def _cosine_from_score(score: float, space_type: str) -> float:
    """Cosine similarity from an OpenSearch k-NN score, for unit-length vectors."""
    if space_type == "cosinesimil":
        return 2.0 * score - 1.0  # score = (1 + cos) / 2
    if space_type == "innerproduct":
        return score - 1.0 if score >= 1.0 else 1.0 - 1.0 / score
    # l2: score = 1 / (1 + d^2), and d^2 = 2 - 2 cos for unit vectors
    return 1.0 - (1.0 / score - 1.0) / 2.0 if score > 0 else -1.0


def _keyword_query(keywords, fields, words_needed="1"):
    """Matches the keywords in `fields`, exactly or (counting less) with typos.

    `words_needed` (minimum_should_match): how many of the words a field must have.
    """
    return {
        "bool": {
            "should": [
                {"multi_match": {"query": keywords, "fields": fields, "minimum_should_match": words_needed}},
                {
                    "multi_match": {
                        "query": keywords,
                        "fields": fields,
                        "fuzziness": FUZZINESS,
                        "prefix_length": 1,
                        "boost": FUZZY_BOOST,
                        "minimum_should_match": words_needed,
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


def _keyword_candidates(client, keywords, fields, filters, size):
    body = {
        "size": size,
        "_source": {"excludes": SOURCE_EXCLUDES},
        "query": {"bool": {"must": [_keyword_query(keywords, fields)], "filter": filters}},
    }
    hits = client.search(index=AUCTUS_INDEX_NAME, body=body)["hits"]["hits"]
    return {h["_id"]: (float(h["_score"]), h["_source"]) for h in hits}


def _semantic_candidates(client, vector, filters, size):
    """Datasets at least SEMANTIC_MIN_SIMILARITY similar to the query, as {id: (cosine, source)}."""
    engine, space = _vector_method(client, AUCTUS_INDEX_NAME)
    if engine in _ENGINES_WITH_KNN_FILTER:
        # Filtered while searching: the k nearest datasets that pass the filters.
        knn = {"vector": vector, "k": size}
        if filters:
            knn["filter"] = {"bool": {"filter": filters}}
        query = {"knn": {"dataset_vector": knn}}
    else:
        # nmslib can't filter while searching: ask for more neighbours so that
        # enough are left after the filters.
        k = size * 5 if filters else size
        query = {"bool": {"must": [{"knn": {"dataset_vector": {"vector": vector, "k": k}}}], "filter": filters}}
    body = {"size": size, "_source": {"excludes": SOURCE_EXCLUDES}, "query": query}
    hits = client.search(index=AUCTUS_INDEX_NAME, body=body)["hits"]["hits"]
    found = {}
    for h in hits:
        cosine = _cosine_from_score(float(h["_score"]), space)
        if cosine >= SEMANTIC_MIN_SIMILARITY:
            found[h["_id"]] = (cosine, h["_source"])
    return found


def _or_unknown(clause, field, soft):
    """`clause`, also passed by datasets without `field` when `soft`."""
    if not soft:
        return clause
    unknown = {"bool": {"must_not": [{"exists": {"field": field}}]}}
    return {"bool": {"should": [clause, unknown], "minimum_should_match": 1}}


def _overlaps(coverage, start, end):
    """Whether a dataset's dates overlap the asked ones (ISO dates, either may be None)."""
    first, last = coverage.get("start"), coverage.get("end")
    return not (start and last and last[:10] < start[:10]) and not (end and first and first[:10] > end[:10])


def _coverage_weight(source, soft_bbox, start=None, end=None):
    """Lowers a dataset kept by a soft filter although its location or dates aren't known or its dates don't match."""
    weight = 1.0
    if soft_bbox and not (source.get("spatial_coverage") or {}).get("areas"):
        weight *= UNKNOWN_PLACE_WEIGHT
    if start or end:
        coverage = source.get("temporal_coverage") or {}
        if not (coverage.get("start") or coverage.get("end")):  # stored with empty dates when unknown
            weight *= UNKNOWN_DATES_WEIGHT
        elif not _overlaps(coverage, start, end):
            weight *= OTHER_DATES_WEIGHT
    return weight


def _combine(keyword, semantic, weight=None):
    """Rank the union of both parts by the weighted sum of their scaled scores.

    Returns [(id, source, matched_by)], best first, where matched_by lists
    "keywords" and/or "meaning" (the semantic part).
    """
    best_kw = max((s for s, _ in keyword.values()), default=0.0) or 1.0
    best_sem = max((s for s, _ in semantic.values()), default=0.0) or 1.0
    scored = []
    for doc_id in keyword.keys() | semantic.keys():
        kw = keyword[doc_id][0] / best_kw if doc_id in keyword else 0.0
        sem = semantic[doc_id][0] / best_sem if doc_id in semantic else 0.0
        source = (keyword.get(doc_id) or semantic[doc_id])[1]
        score = KEYWORD_WEIGHT * kw + SEMANTIC_WEIGHT * sem
        scored.append((score * weight(source) if weight else score, kw, doc_id, source))
    scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
    return [
        (doc_id, source, [m for m, part in (("keywords", keyword), ("meaning", semantic)) if doc_id in part])
        for _, _, doc_id, source in scored
    ]


# "Did you mean": fields whose words are offered as spelling corrections, and
# how close a correction must be (the suggester's score: 1 - edits / length, so
# one edit in a 4-letter word is 0.75). Lower scores turn nonsense into words
# ("asdf" -> "ads").
SUGGEST_FIELDS = ["title", "tags", "category", "description"]
SUGGEST_MIN_SCORE = 0.7


def _suggestion(client, keywords, fields, filters):
    """A corrected spelling of `keywords` that finds datasets, or None.

    Only called when nothing matched. Each misspelled word is replaced by the
    closest word in the catalog (from any of SUGGEST_FIELDS), and the result is
    offered only if it matches some dataset under the same filters.
    """
    suggest = {"text": keywords}
    for field in SUGGEST_FIELDS:
        suggest[field] = {
            "term": {
                "field": field,
                # Only words that don't occur in the field get corrections.
                "suggest_mode": "missing",
                "min_word_length": 3,
                "prefix_length": 1,
                "size": 1,
            }
        }
    response = client.search(index=AUCTUS_INDEX_NAME, body={"size": 0, "suggest": suggest})

    # Best correction per word (by its position in the query) across fields.
    best = {}
    for field in SUGGEST_FIELDS:
        for entry in response.get("suggest", {}).get(field, []):
            for option in entry.get("options", []):
                if option["score"] < SUGGEST_MIN_SCORE:
                    continue
                key = (entry["offset"], entry["length"])
                if key not in best or (option["score"], option["freq"]) > (best[key]["score"], best[key]["freq"]):
                    best[key] = option
    if not best:
        return None

    corrected = keywords
    for (offset, length), option in sorted(best.items(), reverse=True):
        corrected = corrected[:offset] + option["text"] + corrected[offset + length :]
    if corrected.lower() == keywords.lower():
        return None

    count = client.count(
        index=AUCTUS_INDEX_NAME,
        body={"query": {"bool": {"must": [_keyword_query(corrected, fields)], "filter": filters}}},
    )
    return corrected if count.get("count", 0) > 0 else None


AGGREGATIONS = {
    "sources_count": {"terms": {"field": "domain"}},
    "types_count": {"terms": {"field": "types"}},
}
# The semantic types of columns, for the semantic type filter: all of them (a
# run has about a thousand for the whole catalog), most common first. The size
# is only a safeguard against a run with far more types than that.
SEMANTIC_TYPES_AGGREGATION = {"terms": {"field": "stratyper_types", "size": 5000}}


def _facets(semantic_filter: dict | None) -> dict:
    """Aggregations for a search whose semantic type filter (if any) is a
    post_filter: the semantic type counts leave it out, so picking a type keeps
    the other types listed with their counts; the other counts apply it."""
    if semantic_filter is None:
        return {**AGGREGATIONS, "semantic_types_count": SEMANTIC_TYPES_AGGREGATION}
    return {
        "semantic_types_count": SEMANTIC_TYPES_AGGREGATION,
        "with_semantic_filter": {"filter": semantic_filter, "aggs": AGGREGATIONS},
    }


def _flat_facets(aggregations: dict) -> dict:
    """The aggregations of _facets() as sources_count, types_count, semantic_types_count."""
    nested = aggregations.pop("with_semantic_filter", None) or {}
    return {**aggregations, **{name: nested[name] for name in AGGREGATIONS if name in nested}}


def _clean_result(src: dict) -> dict:
    # Plots are excluded from _source; older documents may still carry some.
    prof = src.get("profiler_metadata")
    if isinstance(prof, dict) and isinstance(prof.get("columns"), list):
        for c in prof["columns"]:
            if isinstance(c, dict):
                c.pop("plot", None)
    src.pop("dataset_vector", None)
    # Records indexed before links were stored get them from their provider.
    add_dataset_links(src)
    return src


@router.post("/api/v1/search")
def search(req: SearchQueryRequest):  # not async: it blocks, so it runs in a thread and the server keeps answering
    """
    Search datasets using hybrid keyword and semantic vector search.

    With keywords, two searches run, both restricted by the filters:

    - keyword: BM25 over the title, the description chosen by
      `description_source`, the portal's category and tags, and the column
      names, tolerating typos in longer words;
    - semantic: the datasets whose embedding (title, AutoDDG description,
      category and tags, and original description; all-MiniLM-L6-v2) is
      closest to the query's,
      keeping only those with a
      cosine similarity of at least `SEMANTIC_MIN_SIMILARITY`, so unrelated
      queries return nothing instead of the nearest datasets.

    Each part's scores are divided by its best score, and datasets are ranked
    by the weighted sum (`KEYWORD_WEIGHT`, `SEMANTIC_WEIGHT`). Without
    keywords, all datasets that pass the filters are returned.

    Args:
        req (SearchQueryRequest): Query parameters including:
            - `keywords`: optional free-text to match and vectorize
            - `source`: optional list or single source/domain
            - `types`: optional list or single type
            - `semantic_types`: optional list of semantic types of columns
              (StraTyper); datasets with a column of any of them
            - `temporal_start` / `temporal_end`: ISO date strings to filter temporal coverage
            - `bbox`: bounding box [min_lon, min_lat, max_lon, max_lat]. Matches
              datasets with sampled points in that area
              (`spatial_coverage.areas`); datasets without locations never match.
            - `limit`: number of results to return
            - `offset`: pagination offset

    Returns:
        A dict with:
            - `total`: total number of matching datasets.
            - `results`: list of dataset source documents (without embeddings or plots).
              With keywords, each has `matched_by`: "keywords" and/or "meaning"
              (found by the semantic part).
            - `aggregations`: facet counts for `sources_count`, `types_count` and
              `semantic_types_count` (the 200 most common) over all matching
              datasets. `semantic_types_count` leaves out the `semantic_types`
              filter, so the other types stay listed when one is picked.
            - `suggestion`: with keywords and no results, a corrected spelling
              that finds datasets ("crme" -> "crime"), else null.

    Raises:
        HTTPException: If required backends or dependencies are missing or an
            error occurs while querying the search backend.
    """
    try:
        client = get_client()
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    filter_clauses = []

    if isinstance(req.source, list):
        source_values = [item for item in req.source if item]
        if source_values:
            filter_clauses.append({"terms": {"domain": source_values}})
    elif req.source:
        filter_clauses.append({"term": {"domain": {"value": req.source}}})

    if isinstance(req.types, list):
        type_values = [item for item in req.types if item]
        if type_values:
            filter_clauses.append({"terms": {"types": type_values}})
    elif req.types:
        filter_clauses.append({"term": {"types": {"value": req.types}}})

    # Kept apart from the other filters: applied as a post_filter for the totals
    # and pages (see _facets), and with them to find the candidates.
    semantic_type_values = [item for item in (req.semantic_types or []) if item]
    semantic_filter = {"terms": {"stratyper_types": semantic_type_values}} if semantic_type_values else None

    # Only for a search with words: filters alone would list every dataset
    # without a known location.
    soft = set(req.soft_filters or []) if (req.keywords or "").strip() else set()
    # Older clients send "temporal" for the whole range.
    soft_start = req.temporal_start if "temporal" in soft or "temporal_start" in soft else None
    soft_end = req.temporal_end if "temporal" in soft or "temporal_end" in soft else None
    soft_bbox = "bbox" in soft and bool(req.bbox)

    # Temporal overlap: ensure dataset window overlaps requested window
    # (dates read from the question only lower the others, see _coverage_weight)
    if req.temporal_start and not soft_start:
        # dataset.end >= temporal_start
        clause = {"range": {"temporal_coverage.end": {"gte": req.temporal_start}}}
        filter_clauses.append(clause)
    if req.temporal_end and not soft_end:
        # dataset.start <= temporal_end
        clause = {"range": {"temporal_coverage.start": {"lte": req.temporal_end}}}
        filter_clauses.append(clause)

    if req.bbox:
        try:
            min_lon, min_lat, max_lon, max_lat = req.bbox
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid bbox format; expected [min_lon, min_lat, max_lon, max_lat]")

        envelope = [[min_lon, max_lat], [max_lon, min_lat]]
        # Match the areas where the dataset has data (clusters of points), not
        # one box around all of it: a dataset with points in Manhattan and in
        # Buffalo shouldn't match a search over Albany.
        clause = {
            "geo_shape": {
                "spatial_coverage.areas": {
                    "shape": {"type": "envelope", "coordinates": envelope},
                    "relation": "intersects",
                }
            }
        }
        filter_clauses.append(_or_unknown(clause, "spatial_coverage.areas", soft_bbox))

    keywords = (req.keywords or "").strip()

    if not keywords:
        # Browsing with filters only: no ranking to combine.
        body = {
            "query": {"bool": {"filter": filter_clauses}},
            "_source": {"excludes": SOURCE_EXCLUDES},
            "aggs": _facets(semantic_filter),
        }
        if semantic_filter:
            body["post_filter"] = semantic_filter
        try:
            resp = client.search(index=AUCTUS_INDEX_NAME, body=body, size=req.limit, from_=req.offset)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Search backend error: {exc}")
        total = resp.get("hits", {}).get("total")
        total_count = total.get("value", 0) if isinstance(total, dict) else int(total or 0)
        results = [_clean_result(h.get("_source", {})) for h in resp.get("hits", {}).get("hits", [])]
        return {
            "total": total_count,
            "results": results,
            "aggregations": _flat_facets(resp.get("aggregations", {})),
            "suggestion": None,
        }

    try:
        keyword_fields = description_fields_for(req.description_source) + KEYWORD_EXTRA_FIELDS
    except ValueError as exc:
        # A typo'd source must not silently fall back to the default arm.
        raise HTTPException(status_code=400, detail=str(exc))

    candidates = max(CANDIDATES, req.offset + req.limit)
    all_filters = filter_clauses + ([semantic_filter] if semantic_filter else [])
    try:
        keyword = _keyword_candidates(client, keywords, keyword_fields, all_filters, candidates)
        semantic = _semantic_candidates(client, build_query_vector(keywords), all_filters, candidates)
        # Search again with the words datasets use for what the question asks. Not
        # when nothing matched: the LLM makes up words for nonsense too.
        words = search_words(req.question) if keyword or semantic else []
        if words:
            query = " ".join([keywords, *words])
            keyword = _keyword_candidates(client, query, keyword_fields, all_filters, candidates)
            semantic = _semantic_candidates(client, build_query_vector(query), all_filters, candidates)
        ranked = _combine(keyword, semantic, lambda s: _coverage_weight(s, soft_bbox, soft_start, soft_end))
        ranked = rerank(req.question, ranked)

        # Total and facets: datasets that pass the filters and have most of the
        # words, or are candidates.
        match_query = {
            "bool": {
                "filter": filter_clauses,
                "should": [
                    _keyword_query(keywords, keyword_fields, COUNT_WORDS_NEEDED),
                    {"ids": {"values": list(keyword.keys() | semantic.keys())}},
                ],
                "minimum_should_match": 1,
            }
        }
        count_body = {"size": 0, "track_total_hits": True, "query": match_query, "aggs": _facets(semantic_filter)}
        if semantic_filter:
            count_body["post_filter"] = semantic_filter
        counts = client.search(index=AUCTUS_INDEX_NAME, body=count_body)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Search backend error: {exc}")

    total = counts.get("hits", {}).get("total")
    total_count = total.get("value", 0) if isinstance(total, dict) else int(total or 0)
    page = ranked[req.offset : req.offset + req.limit]
    results = [{**_clean_result(source), "matched_by": matched_by} for _, source, matched_by in page]

    suggestion = None
    if total_count == 0:
        try:
            suggestion = _suggestion(client, keywords, keyword_fields, all_filters)
        except Exception:
            suggestion = None  # a missing suggestion shouldn't fail the search

    return {
        "total": total_count,
        "results": results,
        "aggregations": _flat_facets(counts.get("aggregations", {})),
        "suggestion": suggestion,
    }
