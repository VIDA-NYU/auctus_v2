"""OpenSearch initialization and management for Auctus v2 backend."""

import logging
import os

try:
    from opensearchpy import OpenSearch, NotFoundError
except ImportError:
    from opensearchpy import OpenSearch
    NotFoundError = Exception

logger = logging.getLogger(__name__)

OPENSEARCH_HOST = os.getenv("OPENSEARCH_HOST", "localhost")
OPENSEARCH_PORT = int(os.getenv("OPENSEARCH_PORT", "9200"))
# Index names are configurable so a deployment can switch between versions of
# the catalog (e.g. one produced by an improved profiler or AutoDDG) by changing
# environment variables only. The defaults are the original names.
AUCTUS_INDEX_NAME = os.getenv("AUCTUS_INDEX_NAME", "auctus_catalog_master")
AUCTUS_PORTALS_INDEX_NAME = os.getenv("AUCTUS_PORTALS_INDEX_NAME", "auctus_portals_metadata")

# Which description field the full-text (BM25) query targets. Selectable at query
# time so search can rank on the original portal description or on the AutoDDG
# User-Focused (UFD) / Search-Focused (SFD) descriptions
# (see "docs/profiler-metadata.md").
DEFAULT_DESCRIPTION_SOURCE = os.getenv("DEFAULT_DESCRIPTION_SOURCE", "original")
DEFAULT_TITLE_BOOST = 2.0
DESCRIPTION_SOURCE_FIELDS = {
    "original": "description",
    "ufd": "autoddg_description",
    "sfd": "autoddg_search_description",
}

# The generated description fields, defined once so the index mapping, the
# post-hoc put_mapping in init_db, and initialize_os all agree. If these fields
# are ever created by dynamic mapping instead, they get the standard analyzer
# WITHOUT English stopwords while `description` uses text_analyzer WITH them,
# which skews BM25 scoring across description sources.
GENERATED_DESCRIPTION_FIELD_MAPPINGS = {
    "autoddg_description": {"type": "text", "analyzer": "text_analyzer"},
    "autoddg_search_description": {"type": "text", "analyzer": "text_analyzer"},
}


def description_fields_for(
    source: str | None, title_boost: float = DEFAULT_TITLE_BOOST
) -> list[str]:
    """Return the BM25 field list for a description source.

    ``title_boost`` weights the title field; 0 (or negative) drops the title
    entirely, which the retrieval eval uses to remove the title-echo confound.
    Unknown sources raise ValueError so a typo cannot silently evaluate the
    default arm — callers exposed over HTTP should turn that into a 400.
    """
    key = source or DEFAULT_DESCRIPTION_SOURCE
    if key not in DESCRIPTION_SOURCE_FIELDS:
        raise ValueError(
            f"Unknown description_source {source!r}; "
            f"expected one of {sorted(DESCRIPTION_SOURCE_FIELDS)}"
        )
    fields = []
    if title_boost > 0:
        fields.append(f"title^{title_boost:g}")
    fields.append(DESCRIPTION_SOURCE_FIELDS[key])
    return fields


# The model that embeds datasets (storage/arq_worker.py) and search queries
# (api/search.py). Changing it means recreating the index: vectors from two
# models can't be compared.
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"

# The portal's category and tags (Socrata). Text for keyword search, .keyword
# for exact filters or facets later.
TOPIC_FIELD_MAPPINGS = {
    "category": {"type": "text", "analyzer": "text_analyzer", "fields": {"keyword": {"type": "keyword"}}},
    "tags": {"type": "text", "analyzer": "text_analyzer", "fields": {"keyword": {"type": "keyword"}}},
}

# Size of the full dataset (see dataset_size.py).
SIZE_FIELD_MAPPINGS = {
    "row_count": {"type": "long"},
    "column_count": {"type": "integer"},
    "size_bytes": {"type": "long"},
    "size_estimated": {"type": "boolean"},
}

# When Auctus indexed the dataset: `first_indexed_at` when it first entered the
# index, `indexed_at` the last time it was profiled and indexed (the ingest skips
# datasets unchanged at the source, so a later `indexed_at` means an update).
# Set by the worker (see apply_indexing_times); shown on the statistics page.
INDEXING_TIME_FIELD_MAPPINGS = {
    "indexed_at": {"type": "date", "format": "strict_date_optional_time"},
    "first_indexed_at": {"type": "date", "format": "strict_date_optional_time"},
}

# How the dataset was profiled: "full" (every row) or "sample" (the first
# max_sample_rows rows). The ingest reads it to upgrade sampled profiles when
# run with --full-dataset.
PROFILE_MODE_FIELD_MAPPINGS = {
    "profile_mode": {"type": "keyword"},
}

# Semantic types of columns from StraTyper (see column_types.py): per column, and
# all of a dataset's types (for the semantic type filter and its counts), with
# the run they come from.
STRATYPER_FIELD_MAPPINGS = {
    "stratyper_types": {"type": "keyword"},
    "stratyper_run": {"type": "keyword"},
}
STRATYPER_COLUMN_FIELD_MAPPINGS = {
    "stratyper_types": {"type": "keyword"},
}

# The single source of truth for the auctus_catalog_master index mapping.
# Every index-creation path (init_db here, storage/initialize_os.py) MUST use
# this dict rather than keeping its own copy: the codebase used to carry two
# hand-synced copies whose drift produced real bugs (e.g. a bare geo_shape
# spatial_coverage that rejected every document the pipeline actually emits).
DATASETS_MAPPING = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        "index.knn": True,
        "analysis": {
            "analyzer": {
                "text_analyzer": {
                    "type": "standard",
                    "stopwords": "_english_",
                }
            }
        },
    },
    "mappings": {
        "properties": {
            "id": {"type": "keyword"},
            "domain": {"type": "keyword"},
            "provider": {"type": "keyword"},
            "embedding_metadata": {
                "type": "object",
                "properties": {
                    "model_name": {"type": "keyword"},
                    "version": {"type": "integer"},
                },
            },
            "title": {
                "type": "text",
                "analyzer": "text_analyzer",
                "fields": {"keyword": {"type": "keyword"}},
            },
            "description": {
                "type": "text",
                "analyzer": "text_analyzer",
            },
            # AutoDDG-generated descriptions (UFD = readable, SFD = search-optimised).
            # Indexed so /search can rank on them as alternatives to the original.
            **GENERATED_DESCRIPTION_FIELD_MAPPINGS,
            **TOPIC_FIELD_MAPPINGS,
            "source": {"type": "keyword"},
            "download_url": {"type": "keyword", "index": False},
            # The dataset's page on its portal (see providers/).
            "landing_page_url": {"type": "keyword", "index": False},
            **SIZE_FIELD_MAPPINGS,
            **INDEXING_TIME_FIELD_MAPPINGS,
            **PROFILE_MODE_FIELD_MAPPINGS,
            **STRATYPER_FIELD_MAPPINGS,
            "socrata_updated_at": {
                "type": "date",
                "format": "strict_date_optional_time||yyyy-MM-dd",
            },
            "source_updated_at": {
                "type": "date",
                "format": "strict_date_optional_time||yyyy-MM-dd",
            },
            "last_update_date": {
                "type": "date",
                "format": "yyyy-MM-dd",
            },
            "types": {"type": "keyword"},
            "temporal_coverage": {
                "type": "object",
                "properties": {
                    "start": {"type": "date", "format": "yyyy-MM-dd"},
                    "end": {"type": "date", "format": "yyyy-MM-dd"},
                },
            },
            # Must match what the ingestion pipeline actually emits
            # (crawlers/socrata/transformer.py: {"label": ..., "bbox": {"type": "envelope", ...}}).
            # Mapping spatial_coverage as a bare geo_shape made every document with
            # spatial coverage fail to index (mapper_parsing_exception).
            "spatial_coverage": {
                "type": "object",
                "properties": {
                    "label": {"type": "text"},
                    # One box around all the data (see spatial_coverage.py).
                    "bbox": {"type": "geo_shape", "strategy": "recursive"},
                    # Boxes around each cluster of points; the spatial filter
                    # matches these.
                    "areas": {"type": "geo_shape"},
                },
            },
            "profiler_metadata": {
                "type": "object",
                "properties": {
                    "nb_rows": {"type": "long"},
                    "nb_profiled_rows": {"type": "long"},
                    "nb_columns": {"type": "long"},
                    "nb_spatial_columns": {"type": "integer"},
                    "nb_temporal_columns": {"type": "integer"},
                    "nb_numerical_columns": {"type": "integer"},
                    "nb_categorical_columns": {"type": "integer"},
                    "attribute_keywords": {"type": "text", "analyzer": "standard"},
                    "columns": {
                        "type": "nested",
                        "properties": {
                            # text for full-text matching, .raw for exact aggregations
                            "name": {"type": "text", "fields": {"raw": {"type": "keyword"}}},
                            "structural_type": {"type": "keyword"},
                            "semantic_types": {"type": "keyword"},
                            **STRATYPER_COLUMN_FIELD_MAPPINGS,
                            "mean": {"type": "float"},
                            "stddev": {"type": "float"},
                            "plot": {"type": "object", "enabled": False},
                        },
                    },
                },
            },
            # Embedding of the title, the AutoDDG description, the portal's
            # category and tags, and the original description (all-MiniLM-L6-v2,
            # unit length; see embedding_text in storage/arq_worker.py).
            # Lucene's HNSW applies search filters during the k-NN search
            # (nmslib, used before, can only filter its k results afterwards), and
            # cosine similarity is what the semantic search threshold is set in
            # (see api/search.py). Existing indexes keep their method until they
            # are recreated (make reset-index); the search handles both.
            "dataset_vector": {
                "type": "knn_vector",
                "dimension": 384,
                "method": {
                    "name": "hnsw",
                    "engine": "lucene",
                    "space_type": "cosinesimil",
                },
            },
            "relevance_score": {"type": "float"},
        }
    },
}

PORTALS_MAPPING = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
    },
    "mappings": {
        "properties": {
            "domain": {"type": "keyword"},
            "provider": {"type": "keyword"},
            "display_label": {"type": "keyword"},
            "dataset_count": {"type": "integer"},
            "last_indexed_at": {
                "type": "date",
                "format": "strict_date_optional_time||yyyy-MM-dd'T'HH:mm:ssZ",
            },
        }
    },
}


def get_client():
    """Create and return an OpenSearch client."""
    try:
        return OpenSearch(
            hosts=[{"host": OPENSEARCH_HOST, "port": OPENSEARCH_PORT}],
            http_auth=None,  # Security disabled for development
            use_ssl=False,
            verify_certs=False,
        )
    except Exception as e:
        logger.error(f"Failed to connect to OpenSearch at {OPENSEARCH_HOST}:{OPENSEARCH_PORT}: {e}")
        raise


def index_exists(client, index_name):
    """Check if an index exists."""
    try:
        return client.indices.exists(index=index_name)
    except Exception as e:
        logger.error(f"Error checking index existence: {e}")
        return False


def create_index(client, index_name, mapping):
    """Create an index with the given mapping."""
    try:
        client.indices.create(index=index_name, body=mapping)
        logger.info(f"Created index: {index_name}")
        return True
    except Exception as e:
        error_msg = str(e).lower()
        # Check if index already exists (various error message formats)
        if (
            "already exists" in error_msg
            or "already_exists" in error_msg
            or "resource_already_exists" in error_msg
        ):
            logger.info(f"Index {index_name} already exists (no action taken)")
            return True
        logger.error(f"Error creating index: {e}")
        return False


def index_count(client, index_name):
    """Get the document count in an index."""
    try:
        result = client.count(index=index_name)
        return result["count"]
    except Exception as e:
        logger.error(f"Error counting documents: {e}")
        return 0


def transform_spatial_coverage(spatial_coverage):
    """
    Transform spatial_coverage from bbox format to geo_shape envelope format.

    Input: {"bbox": [lat_min, lon_min, lat_max, lon_max], "label": "..."}
    Output: {"type": "envelope", "coordinates": [[lon_min, lat_min], [lon_max, lat_max]]}
    """
    if not spatial_coverage:
        return None

    bbox = spatial_coverage.get("bbox")
    label = spatial_coverage.get("label")

    if not bbox or len(bbox) != 4:
        logger.warning(f"Invalid bbox format: {bbox}")
        return None

    lat_min, lon_min, lat_max, lon_max = bbox

    return {
        "type": "envelope",
        "coordinates": [[lon_min, lat_max], [lon_max, lat_min]],
    }


def init_db():
    """
    Initialize the OpenSearch database.

    - Connects to OpenSearch
    - Creates auctus_catalog_master index if it doesn't exist
    - Does NOT seed data; use run_pipeline_ingest.py (real) or seed_synthetic.py (demo)
    """
    try:
        client = get_client()

        # Test connection
        health = client.cluster.health()
        logger.info(f"OpenSearch cluster health: {health['status']}")

        # Check if index exists
        if not index_exists(client, AUCTUS_INDEX_NAME):
            logger.info(f"Index {AUCTUS_INDEX_NAME} does not exist. Creating...")
            if create_index(client, AUCTUS_INDEX_NAME, DATASETS_MAPPING):
                logger.info(f"Successfully created index {AUCTUS_INDEX_NAME}")
            else:
                logger.error(f"Failed to create index {AUCTUS_INDEX_NAME}")
                return
        else:
            try:
                client.indices.put_mapping(
                    index=AUCTUS_INDEX_NAME,
                    body={
                        "properties": {
                            "domain": {"type": "keyword"},
                            "provider": {"type": "keyword"},
                            "landing_page_url": {"type": "keyword", "index": False},
                            **SIZE_FIELD_MAPPINGS,
                            "spatial_coverage": {
                                "properties": {"areas": {"type": "geo_shape"}},
                            },
                        }
                    },
                )
            except Exception as exc:
                logger.debug("Could not update dataset index mapping with portal fields: %s", exc)
            # Separately, so a conflict above (e.g. a size field created earlier
            # by dynamic mapping with another type) doesn't leave them out:
            # search and its spelling suggestions query these fields.
            try:
                client.indices.put_mapping(
                    index=AUCTUS_INDEX_NAME,
                    body={"properties": TOPIC_FIELD_MAPPINGS},
                )
            except Exception as exc:
                logger.warning(
                    "Could not add the category/tags fields to the %s mapping: %s",
                    AUCTUS_INDEX_NAME,
                    exc,
                )
            try:
                client.indices.put_mapping(
                    index=AUCTUS_INDEX_NAME,
                    body={"properties": {**INDEXING_TIME_FIELD_MAPPINGS, **PROFILE_MODE_FIELD_MAPPINGS}},
                )
            except Exception as exc:
                logger.warning(
                    "Could not add the indexed_at/first_indexed_at/profile_mode fields to the %s mapping: %s",
                    AUCTUS_INDEX_NAME,
                    exc,
                )
            try:
                client.indices.put_mapping(
                    index=AUCTUS_INDEX_NAME,
                    body={
                        "properties": {
                            **STRATYPER_FIELD_MAPPINGS,
                            "profiler_metadata": {
                                "properties": {
                                    "columns": {"type": "nested", "properties": STRATYPER_COLUMN_FIELD_MAPPINGS},
                                },
                            },
                        }
                    },
                )
            except Exception as exc:
                logger.warning(
                    "Could not add the StraTyper semantic type fields to the %s mapping: %s",
                    AUCTUS_INDEX_NAME,
                    exc,
                )
            # Pre-existing indices were created before the evaluation-arm description
            # fields existed. Without this, the first ingested document would create
            # them via dynamic mapping with the wrong analyzer (no English stopwords),
            # silently skewing cross-arm BM25 comparisons. put_mapping is a no-op when
            # the fields already exist with this definition, and fails loudly on a
            # conflicting dynamic mapping — in that case the index must be recreated.
            try:
                client.indices.put_mapping(
                    index=AUCTUS_INDEX_NAME,
                    body={"properties": GENERATED_DESCRIPTION_FIELD_MAPPINGS},
                )
            except Exception as exc:
                logger.warning(
                    "Could not add AutoDDG description fields to the %s mapping: %s. "
                    "If they were already created by dynamic mapping, recreate the index "
                    "before running the retrieval eval (analyzer mismatch skews BM25).",
                    AUCTUS_INDEX_NAME,
                    exc,
                )

        if not index_exists(client, AUCTUS_PORTALS_INDEX_NAME):
            logger.info(f"Index {AUCTUS_PORTALS_INDEX_NAME} does not exist. Creating...")
            if create_index(client, AUCTUS_PORTALS_INDEX_NAME, PORTALS_MAPPING):
                logger.info(f"Successfully created index {AUCTUS_PORTALS_INDEX_NAME}")
            else:
                logger.error(f"Failed to create index {AUCTUS_PORTALS_INDEX_NAME}")
                return

        # init_db only ensures the indexes and mappings exist — it does NOT seed
        # data. Real data is populated by the ingestion pipeline
        # (run_pipeline_ingest.py); synthetic demo data is loaded explicitly via
        # seed_synthetic.py. Just report the current document count here.
        count = index_count(client, AUCTUS_INDEX_NAME)
        logger.info(f"Index {AUCTUS_INDEX_NAME} has {count} documents")

    except Exception as e:
        logger.error(f"Error initializing database: {e}")
        raise
