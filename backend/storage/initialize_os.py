#!/usr/bin/env python3
"""Initialize a clean OpenSearch index and apply schema mappings.

Usage: run from repository root or the `backend/` directory:

    python -m storage.initialize_os

The script connects to http://localhost:9200 by default. It deletes the
catalog index (``AUCTUS_INDEX_NAME``, default `auctus_catalog_master`) if
present and recreates it with the supplied mapping. It also attempts to create an index pattern in OpenSearch Dashboards
at http://localhost:5601 for immediate UI access.
"""
import os
import time
import sys
from pathlib import Path

# Adjust path so we can import storage.opensearch_client from this script
sys.path.insert(0, str(Path(__file__).parent.parent))

try:
    from opensearchpy import OpenSearch
except Exception as exc:  # pragma: no cover - runtime dependency
    print("Required package 'opensearch-py' is not installed.")
    print("Install with: pip install opensearch-py")
    raise

try:
    import httpx
except Exception as exc:  # pragma: no cover - runtime dependency
    print("Required package 'httpx' is not installed.")
    print("Install with: pip install httpx")
    raise

# The datasets mapping is single-sourced in opensearch_client so this recreate
# script can never drift from the mapping init_db applies.
from storage.opensearch_client import DATASETS_MAPPING as MAPPING

try:
    from storage.opensearch_client import AUCTUS_PORTALS_INDEX_NAME, PORTALS_MAPPING
except Exception as exc:
    print(f"Warning: Could not import portals index info: {exc}")
    AUCTUS_PORTALS_INDEX_NAME = os.getenv("AUCTUS_PORTALS_INDEX_NAME", "auctus_portals_metadata")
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


# Same env-configurable name as storage.opensearch_client (imported above
# alongside the mapping), so this script resets the index the app is using.
from storage.opensearch_client import AUCTUS_INDEX_NAME


def get_client():
    host = os.getenv("OPENSEARCH_HOST", "localhost")
    port = int(os.getenv("OPENSEARCH_PORT", "9200"))
    user = os.getenv("OPENSEARCH_USER") or os.getenv("OPENSEARCH_USERNAME")
    password = os.getenv("OPENSEARCH_PASS") or os.getenv("OPENSEARCH_PASSWORD")

    hosts = [{"host": host, "port": port}]

    kwargs = {
        "hosts": hosts,
        "use_ssl": False,
        "verify_certs": False,
        "ssl_show_warn": False,
    }

    # If credentials present, use them; otherwise rely on no-auth local instance.
    if user and password:
        kwargs["http_auth"] = (user, password)

    client = OpenSearch(**kwargs)
    return client


def recreate_index(client):
    if client.indices.exists(index=AUCTUS_INDEX_NAME):
        print(f"Index '{AUCTUS_INDEX_NAME}' exists — deleting...")
        client.indices.delete(index=AUCTUS_INDEX_NAME)
        # small pause to let the cluster register deletion
        time.sleep(0.5)

    print(f"Creating index '{AUCTUS_INDEX_NAME}' with mappings...")
    client.indices.create(index=AUCTUS_INDEX_NAME, body=MAPPING)

    if client.indices.exists(index=AUCTUS_PORTALS_INDEX_NAME):
        print(f"Index '{AUCTUS_PORTALS_INDEX_NAME}' exists — deleting...")
        client.indices.delete(index=AUCTUS_PORTALS_INDEX_NAME)
        time.sleep(0.5)

    print(f"Creating index '{AUCTUS_PORTALS_INDEX_NAME}' with mappings...")
    client.indices.create(index=AUCTUS_PORTALS_INDEX_NAME, body=PORTALS_MAPPING)


def create_dashboard_index_pattern(index_name: str = AUCTUS_INDEX_NAME):
    """Automatically create the index pattern in OpenSearch Dashboards.
    
    This allows developers to immediately browse the index
    without manual configuration via the Dashboards UI.
    
    Fails gracefully if Dashboards is not available or still bootstrapping.
    """
    # Configurable so the script works both on the host (localhost) and inside a
    # container, where Dashboards is reachable by its Compose service name
    # (e.g. DASHBOARDS_URL=http://dashboards:5601).
    dashboards_url = os.getenv("DASHBOARDS_URL", "http://localhost:5601")
    pattern_url = f"{dashboards_url}/api/saved_objects/index-pattern/{index_name}"
    
    payload = {
        "attributes": {
            "title": index_name
        }
    }
    
    headers = {
        "osd-xsrf": "true",
        "Content-Type": "application/json"
    }
    
    try:
        response = httpx.post(pattern_url, json=payload, headers=headers, timeout=5.0)
        if response.status_code in [200, 201]:
            print(f"✨ OpenSearch Dashboards index pattern '{index_name}' automatically created.")
        elif response.status_code == 409:
            # Pattern may already exist; this is not an error
            print(f"ℹ️  OpenSearch Dashboards index pattern '{index_name}' already exists.")
        else:
            print(f"⚠️  Failed to create Dashboards index pattern for '{index_name}' (HTTP {response.status_code}). Continuing without it.")
    except Exception as exc:
        # Dashboards may not be running; fail gracefully
        print(f"⚠️  OpenSearch Dashboards is not available ({exc}). Skipping index pattern creation.")
        print(f"    You can manually create the index pattern via the Dashboards UI at {dashboards_url}")



def main():
    print("Connecting to OpenSearch...")
    client = get_client()

    # basic cluster info
    try:
        info = client.info()
        print("Connected to OpenSearch:", info.get("version", {}).get("number", "unknown"))
    except Exception as exc:
        print("Failed to connect to OpenSearch at http://localhost:9200")
        print(exc)
        sys.exit(1)

    recreate_index(client)
    print("✅ OpenSearch indexes initialized cleanly with schema mappings.")
    
    # Attempt to create dashboard index patterns automatically
    create_dashboard_index_pattern(AUCTUS_INDEX_NAME)
    create_dashboard_index_pattern(AUCTUS_PORTALS_INDEX_NAME)


if __name__ == "__main__":
    main()
