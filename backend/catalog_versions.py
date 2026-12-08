#!/usr/bin/env python3
"""Manage catalog versions: export, publish, list and delete.

A *catalog version* is one complete copy of the data Auctus serves:

    OpenSearch index  auctus_catalog_<version>    (search documents)
    MinIO bucket      auctus-profiles-<version>   (full profile JSON per dataset)

The version produced by the regular ingest pipeline is called ``master`` and
uses the original names (``auctus_catalog_master`` / ``auctus-dataset-profiles``).
The backend serves whichever version AUCTUS_INDEX_NAME / PROFILE_BUCKET_NAME
point to, so a new version can be tried by publishing it and switching those
two settings, with no re-ingest and no new image.

A version is exchanged as a folder of profile files, in exactly the format the
worker stores in MinIO:

    <folder>/
      manifest.json                (written by export; ignored by publish)
      profiles/<dataset_id>_profile.json

Each profile must contain ``id``, ``title``, ``domain`` and ``provider``.
``publish`` uploads the profiles unchanged and rebuilds the search documents
from them with the same code the worker uses (isolate_search_payload and
attach_embedding), so the index always matches the app's mapping.

Usage (from the backend/ directory, or /app inside the worker image):

    python3 catalog_versions.py list
    python3 catalog_versions.py export  master       ./catalog-master
    python3 catalog_versions.py publish profiler-v2  ./catalog-profiler-v2 [--replace]
    python3 catalog_versions.py delete  profiler-v2
    python3 catalog_versions.py names   profiler-v2   # prints "<index> <bucket>"

A folder of ``-`` means a .tar.gz of that folder on stdout (export) or stdin
(publish). The Makefile in the deployment repo uses this to move data in and out
of the worker pod through ``kubectl exec`` without temporary files in the pod.
    python3 catalog_versions.py exists  profiler-v2   # exit code 0 if both exist

Connection settings come from the usual environment variables
(OPENSEARCH_HOST, MINIO_ENDPOINT, MINIO_ACCESS_KEY, ...).
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

MASTER = "master"
MASTER_INDEX = "auctus_catalog_master"
MASTER_BUCKET = "auctus-dataset-profiles"
INDEX_PREFIX = "auctus_catalog_"
BUCKET_PREFIX = "auctus-profiles-"
PROFILE_SUFFIX = "_profile.json"
REQUIRED_FIELDS = ("id", "title", "domain", "provider")
# Lowercase letters, digits and hyphens: valid in both an OpenSearch index name
# and a MinIO bucket name (bucket names allow at most 63 characters in total).
VERSION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
BULK_CHUNK = 100


class CatalogError(Exception):
    """A problem to report to the user without a traceback."""


def log(message: str) -> None:
    # Progress goes to stderr so stdout can carry a tar stream (folder "-").
    print(message, file=sys.stderr)


def names(version: str) -> tuple[str, str]:
    """Return (index_name, bucket_name) for a version."""
    if version == MASTER:
        return MASTER_INDEX, MASTER_BUCKET
    if not VERSION_RE.match(version) or version.endswith("-"):
        raise CatalogError(
            f"invalid version name {version!r}: use lowercase letters, digits and "
            "hyphens (max 40 characters), e.g. profiler-v2"
        )
    return INDEX_PREFIX + version, BUCKET_PREFIX + version


def version_of_index(index_name: str) -> str | None:
    if index_name == MASTER_INDEX:
        return MASTER
    if index_name.startswith(INDEX_PREFIX):
        return index_name[len(INDEX_PREFIX):]
    return None


def clients():
    from storage.minio_client import get_storage_client
    from storage.opensearch_client import get_client

    return get_client(), get_storage_client()


def tool_versions() -> dict[str, str]:
    found = {}
    for package in ("atlas-profiler", "autoddg", "sentence-transformers"):
        try:
            found[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            pass
    return found


# ---------------------------------------------------------------------------
# list / exists / names
# ---------------------------------------------------------------------------

def cmd_list(_args) -> None:
    os_client, minio = clients()
    indexes = os_client.cat.indices(index=INDEX_PREFIX + "*", format="json", h="index")
    buckets = {b.name for b in minio.list_buckets()}
    versions = {}
    for row in indexes:
        version = version_of_index(row["index"])
        if version:
            # _count, not _cat's docs.count: the latter also counts the nested
            # sub-documents (e.g. one per profiled column).
            versions[version] = os_client.count(index=row["index"])["count"]
    for bucket in buckets:
        if bucket == MASTER_BUCKET:
            versions.setdefault(MASTER, None)
        elif bucket.startswith(BUCKET_PREFIX):
            versions.setdefault(bucket[len(BUCKET_PREFIX):], None)

    print(f"{'VERSION':<24} {'DATASETS':>8} {'PROFILES':>8}  INDEX / BUCKET")
    for version in sorted(versions, key=lambda v: (v != MASTER, v)):
        index_name, bucket_name = names(version)
        docs = versions[version] if versions[version] is not None else "-"
        if bucket_name in buckets:
            profiles = sum(1 for _ in minio.list_objects(bucket_name, recursive=True))
        else:
            profiles = "-"
        print(f"{version:<24} {docs:>8} {profiles:>8}  {index_name} / {bucket_name}")


def cmd_names(args) -> None:
    print(*names(args.version))


def cmd_exists(args) -> None:
    index_name, bucket_name = names(args.version)
    os_client, minio = clients()
    missing = []
    if not os_client.indices.exists(index=index_name):
        missing.append(f"index {index_name}")
    if not minio.bucket_exists(bucket_name):
        missing.append(f"bucket {bucket_name}")
    if missing:
        raise CatalogError(f"version {args.version!r} not found: missing " + ", ".join(missing))
    print(f"version {args.version!r} exists ({index_name} / {bucket_name})")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def cmd_export(args) -> None:
    if args.folder != "-":
        export_to(args.version, Path(args.folder))
        return
    with tempfile.TemporaryDirectory() as tmp:
        export_to(args.version, Path(tmp))
        with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as tar:
            for path in sorted(Path(tmp).rglob("*")):
                tar.add(path, arcname=str(path.relative_to(tmp)), recursive=False)


def export_to(version: str, out: Path) -> None:
    index_name, bucket_name = names(version)
    os_client, minio = clients()
    if not minio.bucket_exists(bucket_name):
        raise CatalogError(f"bucket {bucket_name} does not exist")

    profiles_dir = out / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    count = 0
    filled = 0
    for obj in minio.list_objects(bucket_name, recursive=True):
        if not obj.object_name.endswith(PROFILE_SUFFIX):
            continue
        response = minio.get_object(bucket_name, obj.object_name)
        try:
            profile = json.loads(response.read())
        finally:
            response.close()
            response.release_conn()
        # The worker stores domain/provider only on the search document, not in
        # the MinIO profile. Copy them in so the export can be published as is.
        if not (profile.get("domain") and profile.get("provider")):
            doc = os_client.get(index=index_name, id=profile.get("id"), ignore=[404])
            source = doc.get("_source") or {}
            for key in ("domain", "provider"):
                if not profile.get(key) and source.get(key):
                    profile[key] = source[key]
                    filled += 1
        (profiles_dir / Path(obj.object_name).name).write_text(json.dumps(profile))
        count += 1

    manifest = {
        "version": version,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_index": index_name,
        "source_bucket": bucket_name,
        "datasets": count,
        "tool_versions_of_exporting_image": tool_versions(),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    log(f"exported {count} profiles from {version!r}")


# ---------------------------------------------------------------------------
# publish
# ---------------------------------------------------------------------------

def load_profiles(folder: Path) -> list[tuple[Path, dict]]:
    """Read and validate every profile; raise with a full report on problems."""
    root = folder / "profiles" if (folder / "profiles").is_dir() else folder
    # Skip hidden files, e.g. the "._*" metadata files macOS tar adds to archives.
    files = sorted(p for p in root.glob("*" + PROFILE_SUFFIX) if not p.name.startswith("."))
    if not files:
        raise CatalogError(f"no *{PROFILE_SUFFIX} files found in {root}")

    problems: list[str] = []
    profiles: list[tuple[Path, dict]] = []
    for path in files:
        try:
            profile = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            problems.append(f"{path.name}: not valid JSON ({exc})")
            continue
        if not isinstance(profile, dict):
            problems.append(f"{path.name}: must be a JSON object")
            continue
        missing = [key for key in REQUIRED_FIELDS if not profile.get(key)]
        if missing:
            problems.append(f"{path.name}: missing {', '.join(missing)}")
            continue
        expected = f"{profile['id']}{PROFILE_SUFFIX}"
        if path.name != expected:
            problems.append(f"{path.name}: file name must be {expected} (from its id)")
            continue
        profiles.append((path, profile))

    if problems:
        shown = "\n  ".join(problems[:50])
        more = f"\n  ... and {len(problems) - 50} more" if len(problems) > 50 else ""
        raise CatalogError(f"{len(problems)} invalid profile(s), nothing was uploaded:\n  {shown}{more}")
    return profiles


def delete_version_data(os_client, minio, index_name: str, bucket_name: str) -> None:
    from minio.deleteobjects import DeleteObject

    if os_client.indices.exists(index=index_name):
        os_client.indices.delete(index=index_name)
    if minio.bucket_exists(bucket_name):
        to_delete = (DeleteObject(o.object_name) for o in minio.list_objects(bucket_name, recursive=True))
        errors = list(minio.remove_objects(bucket_name, to_delete))
        if errors:
            raise CatalogError(f"could not delete objects from {bucket_name}: {errors[:3]}")
        minio.remove_bucket(bucket_name)


def cmd_publish(args) -> None:
    if args.version == MASTER:
        raise CatalogError(
            "'master' is written by the ingest pipeline and cannot be published to; "
            "publish under another name (e.g. a restore-<date> version) and switch to it"
        )
    names(args.version)  # validate the name before reading any input
    if args.folder != "-":
        publish_from(args.version, Path(args.folder), args.replace)
        return
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as tar:
            # The "data" filter rejects absolute paths, ".." and links that
            # point outside the folder (Python 3.11.4+).
            tar.extractall(tmp, filter="data")
        publish_from(args.version, Path(tmp), args.replace)


def publish_from(version: str, folder: Path, replace: bool) -> None:
    index_name, bucket_name = names(version)
    profiles = load_profiles(folder)
    log(f"validated {len(profiles)} profiles")

    os_client, minio = clients()
    exists = os_client.indices.exists(index=index_name) or minio.bucket_exists(bucket_name)
    if exists and not replace:
        raise CatalogError(
            f"version {version!r} already exists; pass --replace to overwrite it"
        )

    # Imported here, not at module level: these pull in the profiler, pandas and
    # the embedding model, which list/delete/export don't need.
    from opensearchpy import helpers
    from providers import add_dataset_links
    from spatial_coverage import with_recomputed_coverage
    from run_pipeline_ingest import isolate_search_payload
    from storage.arq_worker import attach_embedding, get_embedding_model
    from storage.opensearch_client import DATASETS_MAPPING

    if exists:
        log(f"replacing existing version {version!r}")
        delete_version_data(os_client, minio, index_name, bucket_name)

    os_client.indices.create(index=index_name, body=DATASETS_MAPPING)
    minio.make_bucket(bucket_name)
    model = get_embedding_model()

    def actions():
        for path, profile in profiles:
            data = path.read_bytes()
            minio.put_object(
                bucket_name, path.name, io.BytesIO(data), len(data),
                content_type="application/json",
            )
            # Profiles are uploaded unchanged. The search doc gets links missing
            # from them, and spatial coverage rebuilt from the profiler output,
            # so the spatial filter matches what the profiler found whatever
            # tool wrote the profile.
            document = attach_embedding(
                add_dataset_links(isolate_search_payload(with_recomputed_coverage(profile))),
                model=model,
            )
            yield {"_index": index_name, "_id": profile["id"], "_source": document}

    indexed, errors = helpers.bulk(
        os_client, actions(), chunk_size=BULK_CHUNK, raise_on_error=False, request_timeout=120,
    )
    os_client.indices.refresh(index=index_name)
    if errors:
        for error in errors[:10]:
            log(f"  index error: {json.dumps(error)[:500]}")
        raise CatalogError(
            f"{len(errors)} of {len(profiles)} documents failed to index into {index_name}; "
            "the version is incomplete (fix the profiles and publish again with --replace)"
        )
    log(f"published {indexed} datasets as {version!r} ({index_name} / {bucket_name})")


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------

def cmd_delete(args) -> None:
    if args.version == MASTER:
        raise CatalogError("refusing to delete 'master'")
    index_name, bucket_name = names(args.version)
    os_client, minio = clients()
    delete_version_data(os_client, minio, index_name, bucket_name)
    print(f"deleted version {args.version!r} ({index_name} / {bucket_name})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list versions with dataset and profile counts").set_defaults(func=cmd_list)

    p = sub.add_parser("names", help="print the index and bucket names of a version")
    p.add_argument("version")
    p.set_defaults(func=cmd_names)

    p = sub.add_parser("exists", help="exit 0 if the version's index and bucket both exist")
    p.add_argument("version")
    p.set_defaults(func=cmd_exists)

    p = sub.add_parser("export", help="write a version's profiles to a folder")
    p.add_argument("version")
    p.add_argument("folder", help='output folder, or "-" for a .tar.gz on stdout')
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("publish", help="upload a folder of profiles as a version")
    p.add_argument("version")
    p.add_argument("folder", help='input folder, or "-" for a .tar.gz on stdin')
    p.add_argument("--replace", action="store_true", help="overwrite the version if it exists")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("delete", help="delete a version's index and bucket")
    p.add_argument("version")
    p.set_defaults(func=cmd_delete)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except CatalogError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
