"""Recompute the spatial coverage of already-ingested datasets.

Older ingests gave every dataset without detected locations a default New York
City box, so those datasets matched spatial searches over NYC wherever their
data was from, and the search filter used one big box instead of the clusters
the profiler found. This rebuilds ``spatial_coverage`` (see
spatial_coverage.py) from each dataset's stored profile, in both the MinIO
profile and the search document. Nothing is re-downloaded or re-described.

    python3 fix_spatial_coverage.py                    # dry run on master: show what would change
    python3 fix_spatial_coverage.py --apply            # write the changes
    python3 fix_spatial_coverage.py --version NAME     # a catalog version instead of master

Running it again changes nothing.
"""

from __future__ import annotations

import argparse
import io
import json
import sys

from catalog_versions import MASTER, names
from spatial_coverage import is_placeholder, with_recomputed_coverage


def _summary(coverage) -> str:
    if not coverage:
        return "none"
    areas = coverage.get("areas", {}).get("coordinates", [])
    (west, north), (east, south) = coverage["bbox"]["coordinates"]
    return f"{len(areas) or 'no'} area(s) in [{west:.3f}, {south:.3f}, {east:.3f}, {north:.3f}]"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", default=MASTER, help="catalog version to fix (default: master)")
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = parser.parse_args(argv)

    from opensearchpy import helpers

    from storage.minio_client import get_storage_client
    from storage.opensearch_client import get_client

    index_name, bucket_name = names(args.version)
    os_client, minio = get_client(), get_storage_client()

    changed = unchanged = missing_profile = 0
    for hit in helpers.scan(os_client, index=index_name, query={"query": {"match_all": {}}}):
        dataset_id, document = hit["_id"], hit["_source"]
        object_name = f"{dataset_id}_profile.json"
        try:
            response = minio.get_object(bucket_name, object_name)
            profile = json.loads(response.read())
            response.close()
            response.release_conn()
        except Exception:
            profile = None
            missing_profile += 1

        # The profile has the profiler's full coverage; the search document only
        # a trimmed copy, so compute from the profile when there is one.
        source = profile if profile is not None else document
        new_profile = with_recomputed_coverage(profile) if profile is not None else None
        coverage = with_recomputed_coverage(source).get("spatial_coverage")

        new_document = dict(document)
        if coverage:
            new_document["spatial_coverage"] = coverage
        else:
            new_document.pop("spatial_coverage", None)
        pm = new_document.get("profiler_metadata")
        if isinstance(pm, dict) and is_placeholder(pm.get("spatial_bbox")):
            new_document["profiler_metadata"] = {k: v for k, v in pm.items() if k != "spatial_bbox"}

        if new_document == document and (profile is None or new_profile == profile):
            unchanged += 1
            continue

        changed += 1
        print(
            f"{dataset_id:12} {document.get('domain', ''):26} "
            f"{_summary(document.get('spatial_coverage'))}  ->  {_summary(coverage)}"
        )
        if args.apply:
            if new_profile is not None:
                data = json.dumps(new_profile, ensure_ascii=False, default=str).encode("utf-8")
                minio.put_object(
                    bucket_name, object_name, io.BytesIO(data), len(data),
                    content_type="application/json",
                )
            os_client.index(index=index_name, id=dataset_id, body=new_document)

    if args.apply:
        os_client.indices.refresh(index=index_name)
    verb = "updated" if args.apply else "would update"
    print(
        f"\n{args.version}: {verb} {changed} dataset(s), {unchanged} already correct"
        + (f", {missing_profile} without a stored profile (fixed from the search document)" if missing_profile else "")
        + ("" if args.apply or not changed else ". Run again with --apply to write.")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
