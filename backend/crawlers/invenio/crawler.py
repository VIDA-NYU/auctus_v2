"""Async InvenioRDM crawler for discovering public tabular files.

Pages through an instance's /api/records search and returns one entry per public
tabular file. Each entry carries the parent record's metadata so the worker can
index the file without another round trip, and so file-level documents keep
their record context for later compendium work.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import os
import re
import zipfile
from typing import Any
from urllib.parse import quote

import httpx

from crawlers.invenio.archives import (
    MAX_ARCHIVE_MEMBERS,
    SMALL_ARCHIVE_BYTES,
    drop_duplicate_formats,
    member_dataset_id,
    member_extension,
    member_pattern,
    open_remote_zip,
    tabular_members,
)
from crawlers.invenio.codebook import MAX_DOC_BYTES, is_documentation, is_labelled_data
from crawlers.invenio import collections as member_collections
from crawlers.invenio.formats import DATABASE_EXTENSIONS, SPECTRUM_EXTENSIONS, TIFF_EXTENSIONS
from crawlers.invenio.http import async_client

LOGGER = logging.getLogger(__name__)

# sqlite / gpkg: one database file, one dataset per table (transformer.profile_database).
TABULAR_EXTENSIONS = {"csv", "tsv", "xlsx", "xls", "parquet", "csv.gz", "tsv.gz", "geojson", "dta", "sqlite", "gpkg", "kml"}
# Zips: small ones become one archive job (downloaded); large ones are listed in
# place and each selected tabular member becomes its own job (see archives.py).
ARCHIVE_EXTENSIONS = {"zip"}
# Members of large zips that share a name pattern (part.#.parquet) across a record
# are one table split into parts: they become one grouped dataset, profiled from a
# sample of parts (see transformer.profile_member_group). Other members of large
# zips are profiled one by one, at most MAX_ARCHIVE_MEMBERS per zip and
# MAX_ARCHIVE_MEMBERS_PER_RECORD per record. Small zips aren't capped per record.
MAX_ARCHIVE_MEMBERS_PER_RECORD = int(os.getenv("MAX_ARCHIVE_MEMBERS_PER_RECORD", "50"))
MIN_GROUP_MEMBERS = int(os.getenv("MIN_GROUP_MEMBERS", "5"))
MAX_GROUP_SAMPLES = int(os.getenv("MAX_GROUP_SAMPLES", "40"))
# Groups up to this size (and total bytes) have every part read rather than a
# sample, so parts with a different schema always become their own dataset and the
# row count is exact. Bigger groups (tile sets of thousands) are sampled.
FULL_SCAN_MEMBERS = int(os.getenv("GROUP_FULL_SCAN_MEMBERS", "200"))
FULL_SCAN_BYTES = int(os.getenv("GROUP_FULL_SCAN_BYTES", str(500 * 1024 * 1024)))
DEFAULT_PAGE_SIZE = 100
UNFILTERED_MAX_RECORDS = int(os.getenv("INVENIO_UNFILTERED_MAX_RECORDS", "2000"))
DEFAULT_MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_SPECTRUM_BYTES = 20 * 1024 * 1024
TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(value: str | None) -> str:
    """InvenioRDM descriptions are HTML; index them as plain text."""
    if not value:
        return ""
    text = TAG_RE.sub(" ", value)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def file_extension(key: str) -> str:
    return member_extension(key)


def summarize_record(record: dict[str, Any], domain: str) -> dict[str, Any]:
    """The record-level fields every file document inherits."""
    metadata = record.get("metadata") or {}
    record_id = record["id"]
    doi = (record.get("pids") or {}).get("doi", {}).get("identifier")
    return {
        "record_id": record_id,
        "title": metadata.get("title") or record_id,
        "description": html_to_text(metadata.get("description")),
        "doi": doi,
        "landing_url": f"https://{domain}/records/{record_id}",
        "publication_date": metadata.get("publication_date"),
        "resource_type": (metadata.get("resource_type") or {}).get("id"),
        "creators": [
            (c.get("person_or_org") or {}).get("name")
            for c in metadata.get("creators") or []
            if (c.get("person_or_org") or {}).get("name")
        ],
        "subjects": [s["subject"] for s in metadata.get("subjects") or [] if s.get("subject")],
        "license": [r.get("id") or (r.get("title") or {}).get("en") for r in metadata.get("rights") or []],
        "publisher": metadata.get("publisher") or domain,
        "access": (record.get("access") or {}).get("files"),
        "updated": record.get("updated"),
        # Codebooks / data dictionaries / READMEs: value labels mark coded columns
        # categorical when the record's tables are profiled (see codebook.py).
        "documentation": [
            {"key": key, "url": f"https://{domain}/api/records/{record_id}/files/{quote(key)}/content",
             "size": entry.get("size")}
            for key, entry in ((record.get("files") or {}).get("entries") or {}).items()
            if (record.get("access") or {}).get("files") == "public"
            and (is_documentation(key) or is_labelled_data(key))
            and (entry.get("size") or 0) <= MAX_DOC_BYTES
        ],
    }


def file_entries(record: dict[str, Any], domain: str, max_file_bytes: int) -> list[dict[str, Any]]:
    """One discovery entry per public tabular file or zip archive in the record."""
    if (record.get("access") or {}).get("files") != "public":
        return []

    record_summary = summarize_record(record, domain)
    files = (record.get("files") or {}).get("entries") or {}
    # One table uploaded in several formats (KS_data.csv + KS_data.xlsx, a .dta next
    # to its CSV) is indexed once; the .dta still serves as the CSV's codebook.
    duplicates = drop_duplicate_formats([k for k in files if file_extension(k) in TABULAR_EXTENSIONS])
    # NYU's Spatial Data Repository uploads each layer twice, in NY State Plane and
    # reprojected ("nyu_2451_34500_PrivateSchools_2015.zip" and
    # "nyu_2451_34500_WGS84_PrivateSchools_2015.zip"): index the WGS84 copy only.
    duplicates |= {k.replace("_WGS84_", "_") for k in files if "_WGS84_" in k} & set(files)
    # Scanned maps come as the scan and its georeferenced copy ("..._original.tif" and
    # "..._georeferenced.tif"): index the georeferenced one.
    duplicates |= {k.replace("_georeferenced.", "_original.") for k in files if "_georeferenced." in k} & set(files)
    entries = []
    for key, entry in files.items():
        extension = file_extension(key)
        if extension not in TABULAR_EXTENSIONS | ARCHIVE_EXTENSIONS | TIFF_EXTENSIONS or key in duplicates:
            continue
        # Zips and TIFFs are read in place (byte ranges), so their size doesn't matter.
        if extension not in ARCHIVE_EXTENSIONS | TIFF_EXTENSIONS and entry.get("size", 0) > max_file_bytes:
            LOGGER.info("Skipping %s/%s: %d bytes exceeds limit", record["id"], key, entry["size"])
            continue
        file_id = entry.get("id") or key
        entries.append({
            # Prefixed with the domain so records from different instances never collide.
            "dataset_id": f"{domain}:{record['id']}:{file_id}",
            "file_key": key,
            "file_extension": extension,
            "file_size": entry.get("size"),
            "file_url": f"https://{domain}/api/records/{record['id']}/files/{quote(key)}/content",
            "source_updated_at": record.get("updated"),
            "record": record_summary,
        })
    # Spectra (FTIR from NYU's conservation lab: one .jdx per sample) are one dataset
    # per record, a row per spectrum read from its header, rather than dozens of
    # two-column wavenumber/absorbance tables.
    spectra = sorted(k for k, e in files.items() if file_extension(k) in SPECTRUM_EXTENSIONS
                     and (e.get("size") or 0) <= MAX_SPECTRUM_BYTES)
    if spectra:
        urls = [f"https://{domain}/api/records/{record['id']}/files/{quote(k)}/content" for k in spectra]
        entries.append({
            "dataset_id": f"{domain}:{record['id']}:spectra",
            "file_key": f"{len(spectra)} spectra (JCAMP-DX)",
            "file_extension": "jdx",
            "file_size": sum(files[k].get("size") or 0 for k in spectra),
            "file_url": urls[0],
            "source_updated_at": record.get("updated"),
            "record": record_summary,
            "spectra": [{"key": k, "url": u, "size": files[k].get("size")} for k, u in zip(spectra, urls)],
        })
    return entries


def archive_member_entries(entry: dict[str, Any], archive: zipfile.ZipFile) -> list[dict[str, Any]]:
    """One entry per tabular member of a (large) archive entry; not yet capped."""
    members = tabular_members(archive)
    archive_info = {"dataset_id": entry["dataset_id"], "file_key": entry["file_key"], "url": entry["file_url"],
                    "size": entry["file_size"], "tabular_members": len(members)}
    return [{
        **entry,
        "dataset_id": member_dataset_id(entry["dataset_id"], info.filename),
        "file_key": f"{entry['file_key']}/{info.filename}",
        "file_extension": member_extension(info.filename),
        "file_size": info.file_size,
        "zip_member": info.filename,
        "archive": archive_info,
    } for info in members]


MAX_IMAGE_SAMPLES = int(os.getenv("MAX_IMAGE_SAMPLES", "12"))


def image_set_job(entry: dict[str, Any], archive: zipfile.ZipFile) -> dict[str, Any] | None:
    """One job for a zip's TIFF images (microscopy stacks, scans, GeoTIFF tiles): their
    headers are sampled, so 6,198 images are one search result, like a tile set."""
    names = sorted((i.filename for i in archive.infolist()
                    if not i.is_dir() and member_extension(i.filename) in TIFF_EXTENSIONS
                    and not i.filename.rsplit("/", 1)[-1].startswith((".", "._"))), key=_natural_key)
    if not names:
        return None
    folders: dict[str, int] = {}
    for name in names:
        folder = name.rsplit("/", 1)[0] if "/" in name else ""
        folders[folder] = folders.get(folder, 0) + 1
    return {**entry, "dataset_id": f"{entry['dataset_id']}:images",
            "file_key": f"{entry['file_key']} ({len(names)} TIFF image{'s' if len(names) > 1 else ''})",
            "file_extension": "tif",
            "image_set": {"total": len(names), "samples": spread_sample(names, MAX_IMAGE_SAMPLES),
                          "folders": dict(sorted(folders.items(), key=lambda kv: -kv[1])[:50])}}


def collection_jobs(entry: dict[str, Any], archive: zipfile.ZipFile) -> list[dict[str, Any]]:
    """One job per kind of non-tabular collection in a zip (crawlers/invenio/collections.py)."""
    by_kind: dict[str, list[str]] = {}
    for info in archive.infolist():
        base = info.filename.rsplit("/", 1)[-1]
        kind = member_collections.kind_of(member_extension(info.filename))
        # Notebook checkpoints and macOS forks are copies, not members.
        if kind and not info.is_dir() and not base.startswith((".", "~$")) \
                and not any(p in info.filename for p in ("/.ipynb_checkpoints/", "__MACOSX/")):
            by_kind.setdefault(kind, []).append(info.filename)
    jobs = []
    for kind, names in by_kind.items():
        if len(names) < member_collections.MIN_MEMBERS[kind]:
            continue
        names.sort(key=_natural_key)
        folders: dict[str, int] = {}
        for name in names:
            folder = name.rsplit("/", 1)[0] if "/" in name else ""
            folders[folder] = folders.get(folder, 0) + 1
        jobs.append({**entry, "dataset_id": f"{entry['dataset_id']}:{kind}",
                     "file_key": f"{entry['file_key']} ({len(names)} {member_collections.LABELS[kind]})",
                     "file_extension": kind,
                     "collection": {"kind": kind, "total": len(names),
                                    "samples": spread_sample(names, member_collections.SAMPLES[kind]),
                                    "folders": dict(sorted(folders.items(), key=lambda kv: -kv[1])[:50]),
                                    "from_names": member_collections.summary_from_names(kind, names)}})
    return jobs


def merge_collections(jobs: list[dict[str, Any]], min_group: int = MIN_GROUP_MEMBERS) -> list[dict[str, Any]]:
    """A record's collections of one kind spread over many zips (76 LiDAR tile zips) as one."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for job in jobs:
        by_kind.setdefault(job["collection"]["kind"], []).append(job)
    out = []
    for kind, group in by_kind.items():
        if len(group) < min_group:
            out += group
            continue
        zips = [{"url": j["file_url"], "size": j["file_size"], "file_key": j["file_key"].split(" (", 1)[0]} for j in group]
        cap = member_collections.SAMPLES[kind]
        per_zip = max(1, cap // len(group))
        samples = [{"zip": k, "member": m} for k, j in enumerate(group) for m in j["collection"]["samples"][:per_zip]]
        total = sum(j["collection"]["total"] for j in group)
        first = group[0]
        out.append({**first, "dataset_id": f"{first['dataset_id'].rsplit(':', 2)[0]}:{kind}",
                    "file_key": f"{total} {member_collections.LABELS[kind]} in {len(group)} zips",
                    "file_size": sum(j["file_size"] or 0 for j in group),
                    "collection": {"kind": kind, "total": total, "zips": zips, "samples": spread_sample(samples, cap),
                                   "folders": {z["file_key"]: j["collection"]["total"] for z, j in zip(zips, group)},
                                   "from_names": first["collection"].get("from_names", {})}})
    return out


def merge_extras(extras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return (merge_image_sets([e for e in extras if e.get("image_set")])
            + merge_collections([e for e in extras if e.get("collection")]))


def merge_image_sets(sets: list[dict[str, Any]], min_group: int = MIN_GROUP_MEMBERS) -> list[dict[str, Any]]:
    """A record's image zips as one set when there are many (a survey's 55 tile zips),
    sampled across every zip; a few zips stay one set each."""
    if len(sets) < min_group:
        return sets
    zips = [{"url": s["file_url"], "size": s["file_size"], "file_key": s["file_key"].split(" (", 1)[0]} for s in sets]
    per_zip = max(1, MAX_IMAGE_SAMPLES // len(sets))
    samples = [{"zip": k, "member": m} for k, s in enumerate(sets) for m in s["image_set"]["samples"][:per_zip]]
    # Capped like a single zip: a TIFF header inside a compressed member can cost a
    # full decompression (~30 s each for the Dublin orthophotos), so 12 spread across
    # the zips, not one per zip.
    samples = spread_sample(samples, MAX_IMAGE_SAMPLES)
    total = sum(s["image_set"]["total"] for s in sets)
    first = sets[0]
    record_prefix = first["dataset_id"].rsplit(":", 2)[0]  # domain:record
    return [{**first, "dataset_id": f"{record_prefix}:images",
             "file_key": f"{total} TIFF images in {len(sets)} zips",
             "file_size": sum(s["file_size"] or 0 for s in sets),
             "image_set": {"total": total, "zips": zips, "samples": samples,
                           "folders": {z["file_key"]: s["image_set"]["total"] for z, s in zip(zips, sets)}}}]


def expand_archive(entry: dict[str, Any], unlisted: set[str] | None = None,
                   image_sets: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """List an archive in place (HTTP Range).

    No tabular members: []. Small archive: one job that downloads it and profiles its
    members. Large archive: one entry per tabular member, to be grouped or capped by
    plan_member_jobs. Archives that can't be listed are added to `unlisted`, so their
    already-indexed members aren't treated as stale. A zip's TIFF images become one
    image-set job, added to `image_sets`.
    """
    try:
        with open_remote_zip(entry["file_url"], entry["file_size"]) as archive:
            members = archive_member_entries(entry, archive)
            images = image_set_job(entry, archive)
            if image_sets is not None:
                image_sets += ([images] if images else []) + collection_jobs(entry, archive)
    except Exception as exc:  # split archives, unsupported compression, network errors
        LOGGER.warning("Could not list archive %s: %r", entry["file_key"], exc)
        if unlisted is not None:
            unlisted.add(entry["dataset_id"])
        return []
    if not members:
        return []
    if (entry.get("file_size") or 0) < SMALL_ARCHIVE_BYTES:
        return [{**entry, "archive_tabular_members": members[0]["archive"]["tabular_members"]}]
    return members


def _natural_key(name: str) -> list:
    """part.2 before part.10."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.lower())]


def _total_hits(page: dict[str, Any]) -> int:
    total = (page.get("hits") or {}).get("total")
    return int(total.get("value", 0) if isinstance(total, dict) else total or 0)


def spread_sample(items: list[Any], k: int) -> list[Any]:
    """k items evenly spaced over `items`, first and last included."""
    if len(items) <= k:
        return list(items)
    if k <= 1:
        return items[:1]
    return [items[round(i * (len(items) - 1) / (k - 1))] for i in range(k)]


def group_dataset_id(member: dict[str, Any], pattern: str) -> str:
    """Stable id of a grouped dataset: the record's id prefix plus the pattern."""
    prefix = member["archive"]["dataset_id"].rsplit(":", 1)[0]  # domain:record
    return f"{prefix}:group:{hashlib.sha1(pattern.encode()).hexdigest()[:12]}"


def partition_labels(members: list[dict[str, Any]]) -> list[str | None]:
    """What tells a group's parts apart, per member: the zip it's in when the parts
    span several zips (one zip per city), else the first folder that differs
    ("oceania/R066_C162.parquet"), else None (one folder of numbered parts)."""
    archives = {m["archive"]["file_key"] for m in members}
    if len(archives) > 1:
        return [re.sub(r"\.zip$", "", m["archive"]["file_key"].rsplit("/", 1)[-1], flags=re.IGNORECASE)
                for m in members]
    dirs = [m["zip_member"].split("/")[:-1] for m in members]
    for depth in range(max((len(d) for d in dirs), default=0)):
        level = [d[depth] if depth < len(d) else "" for d in dirs]
        if len(set(level)) > 1:
            return [v or None for v in level]
    return [None] * len(members)


def group_job(pattern: str, members: list[dict[str, Any]], max_samples: int = MAX_GROUP_SAMPLES,
              full_scan_members: int | None = None, full_scan_bytes: int | None = None) -> dict[str, Any]:
    """One job for all parts of a split table, with the parts to read.

    Small groups read every part. Large ones are sampled across every zip they're
    spread over (one per zip first, then evenly within zips), so coverage reaches
    every zip, e.g. every city of a per-city tile set.
    """
    archives: dict[str, dict[str, Any]] = {}
    by_archive: dict[str, list[dict[str, Any]]] = {}
    labels = partition_labels(members)
    partitions: dict[str, int] = {}
    for member, label in zip(members, labels):
        member["_partition"] = label
        if label is not None:
            partitions[label] = partitions.get(label, 0) + 1
        archive = member["archive"]
        archives.setdefault(archive["dataset_id"], {k: archive[k] for k in ("dataset_id", "file_key", "url", "size")})
        by_archive.setdefault(archive["dataset_id"], []).append(member)
    total_bytes = sum(m["file_size"] or 0 for m in members)
    full_scan = (len(members) <= (FULL_SCAN_MEMBERS if full_scan_members is None else full_scan_members)
                 and total_bytes <= (FULL_SCAN_BYTES if full_scan_bytes is None else full_scan_bytes))
    if full_scan:
        max_samples = len(members)
    else:
        # At least the first and last part of every zip: tiles are numbered in space
        # order, so a single part gives a city only a sliver of its box.
        max_samples = max(max_samples, 2 * len(by_archive))
    per_archive = max(2, max_samples // max(1, len(by_archive)))
    samples = []
    for archive_id, parts in by_archive.items():
        parts.sort(key=lambda m: _natural_key(m["zip_member"]))
        samples += [{"archive": archive_id, "member": m["zip_member"], "file_size": m["file_size"],
                     "partition": m.pop("_partition")}
                    for m in (parts if full_scan else spread_sample(parts, per_archive))]
    for member in members:
        member.pop("_partition", None)
    samples = spread_sample(samples, max_samples)
    first = members[0]
    extension = first["file_extension"]
    return {
        **{k: v for k, v in first.items() if k not in ("zip_member", "archive")},
        "dataset_id": group_dataset_id(first, pattern),
        "file_key": f"{pattern} ({len(members)} parts in {len(archives)} zip{'s' if len(archives) > 1 else ''})",
        "file_extension": extension,
        "file_size": sum(m["file_size"] or 0 for m in members),
        "file_url": first["archive"]["url"],
        "member_group": {
            "pattern": pattern,
            "total_members": len(members),
            "total_bytes": sum(m["file_size"] or 0 for m in members),
            "archives": list(archives.values()),
            "samples": samples,
            "full_scan": full_scan,
            "partitions": partitions,  # label -> number of parts
        },
    }


def plan_member_jobs(members: list[dict[str, Any]], budget: int = MAX_ARCHIVE_MEMBERS_PER_RECORD,
                     per_archive: int = MAX_ARCHIVE_MEMBERS,
                     min_group: int = MIN_GROUP_MEMBERS) -> list[dict[str, Any]]:
    """Jobs for the members of a record's large zips.

    Members sharing a name pattern and extension (at least `min_group` of them)
    become one group job; the rest are profiled one by one, capped per zip and per
    record.
    """
    patterns: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for member in members:
        patterns.setdefault((member_pattern(member["zip_member"]), member["file_extension"]), []).append(member)
    jobs, singles = [], []
    for (pattern, _ext), group in patterns.items():
        if len(group) >= min_group:
            jobs.append(group_job(pattern, group))
        else:
            singles += group
    per_zip: dict[str, int] = {}
    taken = 0
    for member in sorted(singles, key=lambda m: m["file_key"]):
        archive_id = member["archive"]["dataset_id"]
        if taken >= budget:
            break
        if per_zip.get(archive_id, 0) >= per_archive:
            continue
        per_zip[archive_id] = per_zip.get(archive_id, 0) + 1
        taken += 1
        jobs.append(member)
    return jobs


async def discover_invenio_datasets(
    domain: str,
    limit: int = 10,
    query: str = "",
    page_size: int = DEFAULT_PAGE_SIZE,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    http_timeout_seconds: float = 30.0,
    report: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return up to `limit` public tabular files from an InvenioRDM instance.

    If `report` is given it gets "complete" (every page listed, nothing cut by
    `limit`) and "unlisted_archives" (zip ids that couldn't be listed); pruning
    stale docs is only safe on a complete crawl.

    `query` is a Lucene query string. On large instances it is ANDed with a tabular
    file-type filter so the crawl only pages through records worth profiling. Zenodo
    needs a narrow query: it has ~184k datasets with tabular files and allows 25
    results per page and 30 requests per minute anonymously. Instances with at most
    UNFILTERED_MAX_RECORDS matching records are listed whole instead: the search
    index's file types miss some files (UltraViolet's .geojson upload has none), and
    the filter would drop those records silently.
    """
    # InvenioRDM indexes the last extension only (data.csv.gz -> "gz").
    searchable = {ext.rsplit(".", 1)[-1] for ext in TABULAR_EXTENSIONS | ARCHIVE_EXTENSIONS | SPECTRUM_EXTENSIONS
                  | TIFF_EXTENSIONS}
    type_filter = "files.types:(" + " OR ".join(sorted(searchable)) + ")"
    url: str | None = f"https://{domain}/api/records"

    discovered: list[dict[str, Any]] = []
    unlisted: set[str] = set()
    failed = False
    async with async_client(http_timeout_seconds) as client:
        filtered = True
        try:
            probe = await client.get(url, params={"q": query, "size": 1})
            probe.raise_for_status()
            filtered = _total_hits(probe.json()) > UNFILTERED_MAX_RECORDS
        except Exception as exc:
            LOGGER.warning("Could not count %s records (%r); using the file-type filter", domain, exc)
        full_query = (f"({query}) AND {type_filter}" if query else type_filter) if filtered else query
        params: dict[str, Any] | None = {"q": full_query, "size": page_size, "sort": "newest"}
        while url and len(discovered) < limit:
            try:
                response = await client.get(url, params=params)
                if response.status_code == 429:
                    wait = int(response.headers.get("retry-after", 60))
                    LOGGER.info("Rate limited by %s; waiting %d s", domain, wait)
                    await asyncio.sleep(wait)
                    continue
                response.raise_for_status()
                page = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                LOGGER.error("Failed to list records from %s: %s", domain, exc)
                failed = True
                break

            for record in page.get("hits", {}).get("hits", []):
                # Tile sets come split over many zips (an UltraViolet record has 35
                # zips of Parquet tiles, one per city), so members of all of a
                # record's large zips are planned together.
                large_members, image_sets = [], []
                for entry in file_entries(record, domain, max_file_bytes):
                    if entry["file_extension"] not in ARCHIVE_EXTENSIONS:
                        discovered.append(entry)
                        continue
                    jobs = await asyncio.to_thread(expand_archive, entry, unlisted, image_sets)
                    if jobs and not jobs[0].get("zip_member"):  # one small-archive job
                        discovered.extend(jobs)
                    else:
                        large_members.extend(jobs)
                discovered.extend(plan_member_jobs(large_members))
                discovered.extend(merge_extras(image_sets))

            # links.next already carries the query string.
            url, params = (page.get("links") or {}).get("next"), None

    if report is not None:
        report["complete"] = not failed and not url and len(discovered) <= limit
        report["unlisted_archives"] = unlisted
    return discovered[:limit]


def stale_doc_ids(indexed: list[dict[str, Any]], discovered: list[dict[str, Any]],
                  unlisted_archives: set[str] = frozenset()) -> list[str]:
    """Ids of indexed docs that a complete crawl no longer produces.

    `indexed` holds {"id", "archive_dataset_id"} per doc of one domain. A doc is
    kept if discovery produced its id, or it is a member of a small archive that
    was discovered (its members are chosen when the archive is profiled), one of a
    discovered group's per-schema docs, one of a discovered database's per-table docs
    (loose or inside a zip: they hang off the database job's id), one of a discovered workbook's
    per-dataset docs, or a member of an archive that couldn't be
    listed this time. Everything else (deleted or
    restricted records, files removed from a record, members beyond the caps) is
    stale.
    """
    keep_ids = {entry["dataset_id"] for entry in discovered}
    keep_archives = {entry["dataset_id"] for entry in discovered
                     if (entry.get("file_extension") in ARCHIVE_EXTENSIONS and not entry.get("zip_member"))
                     or entry.get("member_group")  # a group's per-schema docs
                     or entry.get("file_extension") in DATABASE_EXTENSIONS  # a database's per-table docs
                     or entry.get("file_extension") in ("xlsx", "xls")}  # a workbook's per-dataset docs
    keep_archives |= set(unlisted_archives)
    return [doc["id"] for doc in indexed
            if doc["id"] not in keep_ids and doc.get("archive_dataset_id") not in keep_archives]


async def main() -> None:
    """Smoke test against NYU UltraViolet."""
    logging.basicConfig(level=logging.INFO)
    for entry in await discover_invenio_datasets("ultraviolet.library.nyu.edu", limit=5):
        print(entry["dataset_id"], entry["file_key"], entry["record"]["title"][:60])


if __name__ == "__main__":
    asyncio.run(main())
