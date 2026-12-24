#!/usr/bin/env python3
"""Copy the whole catalog from one Auctus v2 to another, e.g. the cluster's to
your machine, to work with the same datasets locally.

A snapshot is one .tar.gz with everything the site shows, stored as is (the
embeddings and semantic types included, so nothing is computed again):

    index/NNNN.jsonl     the search documents ({"_id", "_source"} per line)
    portals/NNNN.jsonl   the list of portals, in the same format
    profiles/<name>      each dataset's full profile (MinIO)
    column-types/<name>  the stored StraTyper runs and the one in use (MinIO)

Run from backend/ (or /app in the images):

    python3 catalog_snapshot.py dump auctus-catalog.tar.gz   # "-" for stdout
    python3 catalog_snapshot.py load auctus-catalog.tar.gz   # "-" for stdin

``make download-catalog`` in the deployment repo runs ``dump -`` in the
cluster's worker. ``load`` adds the snapshot to the local index and buckets,
replacing datasets with the same id; datasets only in the local copy stay.
Connection settings come from the usual environment variables.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import sys
import tarfile
from contextlib import nullcontext
from typing import Any, Iterator

from column_types import COLUMN_TYPES_BUCKET_NAME
from storage.minio_client import PROFILE_BUCKET_NAME, ensure_bucket_exists, get_storage_client
from storage.opensearch_client import (
    AUCTUS_INDEX_NAME,
    AUCTUS_PORTALS_INDEX_NAME,
    PORTALS_MAPPING,
    create_index,
    get_client,
    index_exists,
    init_db,
)

DOCS_PER_FILE = 500
# Folder in the snapshot -> (OpenSearch index, or MinIO bucket).
INDEXES = {"index": AUCTUS_INDEX_NAME, "portals": AUCTUS_PORTALS_INDEX_NAME}
BUCKETS = {"profiles": PROFILE_BUCKET_NAME, "column-types": COLUMN_TYPES_BUCKET_NAME}


def log(message: str) -> None:
    print(message, file=sys.stderr)  # stdout may carry the snapshot


def _file(path: str, mode: str):
    """The file, or stdin/stdout for "-"."""
    if path == "-":
        return nullcontext(sys.stdout.buffer if "w" in mode else sys.stdin.buffer)
    return open(path, mode)


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def _documents(client: Any, index: str) -> Iterator[list[dict[str, Any]]]:
    """An index's documents, DOCS_PER_FILE at a time."""
    page = client.search(index=index, scroll="5m", body={"size": DOCS_PER_FILE, "sort": ["_doc"]})
    try:
        while page["hits"]["hits"]:
            yield [{"_id": hit["_id"], "_source": hit["_source"]} for hit in page["hits"]["hits"]]
            page = client.scroll(scroll_id=page["_scroll_id"], scroll="5m")
    finally:
        client.clear_scroll(scroll_id=page["_scroll_id"])


def dump(target: str) -> None:
    client, storage = get_client(), get_storage_client()
    with _file(target, "wb") as out, tarfile.open(fileobj=out, mode="w|gz") as tar:
        for folder, index in INDEXES.items():
            count = 0
            if index_exists(client, index):
                for n, docs in enumerate(_documents(client, index)):
                    lines = "".join(json.dumps(doc, ensure_ascii=False) + "\n" for doc in docs)
                    _add(tar, f"{folder}/{n:04d}.jsonl", lines.encode("utf-8"))
                    count += len(docs)
            log(f"{index}: {count} documents")
        for folder, bucket in BUCKETS.items():
            count = 0
            if storage.bucket_exists(bucket):
                for obj in storage.list_objects(bucket, recursive=True):
                    response = storage.get_object(bucket, obj.object_name)
                    try:
                        _add(tar, f"{folder}/{obj.object_name}", response.read())
                    finally:
                        response.close()
                        response.release_conn()
                    count += 1
                    if count % 500 == 0:
                        log(f"{bucket}: {count} files ...")
            log(f"{bucket}: {count} files")


def load(source: str) -> None:
    client, storage = get_client(), get_storage_client()
    init_db()  # the catalog index with the app's mapping
    if not index_exists(client, AUCTUS_PORTALS_INDEX_NAME):
        create_index(client, AUCTUS_PORTALS_INDEX_NAME, PORTALS_MAPPING)
    for bucket in BUCKETS.values():
        ensure_bucket_exists(storage, bucket)

    counts: dict[str, int] = {}
    errors = 0
    with _file(source, "rb") as stream, tarfile.open(fileobj=stream, mode="r|gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            folder, _, name = member.name.partition("/")
            data = tar.extractfile(member).read()
            if folder in INDEXES:
                index = INDEXES[folder]
                body = []
                for line in data.decode("utf-8").splitlines():
                    doc = json.loads(line)
                    body += [{"index": {"_index": index, "_id": doc["_id"]}}, doc["_source"]]
                response = client.bulk(body=body, request_timeout=300)
                failed = [i["index"] for i in response["items"] if i["index"].get("error")]
                errors += len(failed)
                for item in failed[:3]:
                    log(f"  {index} {item['_id']}: {item['error']}")
                counts[index] = counts.get(index, 0) + len(body) // 2 - len(failed)
            elif folder in BUCKETS and name:
                storage.put_object(BUCKETS[folder], name, io.BytesIO(data), len(data),
                                   content_type="application/json")
                counts[BUCKETS[folder]] = counts.get(BUCKETS[folder], 0) + 1
                if counts[BUCKETS[folder]] % 500 == 0:
                    log(f"{BUCKETS[folder]}: {counts[BUCKETS[folder]]} files ...")
    for index in INDEXES.values():
        client.indices.refresh(index=index)
    for name, count in counts.items():
        log(f"{name}: {count} loaded")
    if errors:
        sys.exit(f"{errors} documents could not be loaded (see above)")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("dump", help="write a snapshot").add_argument("file", help='.tar.gz file, or "-" for stdout')
    sub.add_parser("load", help="load a snapshot").add_argument("file", help='.tar.gz file, or "-" for stdin')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    (dump if args.command == "dump" else load)(args.file)


if __name__ == "__main__":
    main()
