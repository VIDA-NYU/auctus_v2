"""InvenioRDM transformation and profiling engine for Auctus v2.

Turns one discovered file (see crawlers.invenio.crawler) into a catalog record
with the same shape the Socrata transformer emits, plus a `source_record` block
carrying the parent InvenioRDM record's metadata.

Differences from the Socrata path:
- Metadata comes from discovery, so there is no per-dataset metadata request.
- Whole files are profiled: each file is downloaded, normalized once to UTF-8
  comma-separated CSV (any delimiter, encoding, BOM, spreadsheet or zip member),
  and passed to atlas-profiler as a path, which streams every row.
- No fallback bounding box. Repository data is global, so a dataset without
  coordinates gets no spatial coverage instead of a portal-wide default.
"""

from __future__ import annotations

import asyncio
import codecs
import csv
import datetime as dt
import gzip
import hashlib
import io
import itertools
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
from atlas_profiler import process_dataset

from crawlers.coverage import (admin_bbox, bbox_from_profiler, geo_data, temporal_from_profiler,
                               temporal_from_year_columns, zip_bbox)
from crawlers.identifiers import mark_identifier_columns
from crawlers.invenio.archives import (
    SHAPEFILE_SIDECARS,
    SMALL_ARCHIVE_BYTES,
    member_dataset_id,
    member_extension,
    open_remote_zip,
    select_archive_members,
)
from crawlers.invenio.codebook import (MAX_DOC_BYTES, apply_value_labels, documentation_for, is_documentation,
                                       value_labels)
from crawlers.invenio.formats import (DATABASE_EXTENSIONS, READERS, database_tables, read_database_table,
                                      peak_positions, read_jcamp_header, read_spectra, read_tiff_header,
                                      spectrum_xy,
                                      tiff_bbox, tiff_epsg, to_lonlat, TIFF_EXTENSIONS)
from crawlers.invenio.http import async_client
from crawlers.invenio import regions
from crawlers.socrata.transformer import (
    SampleStats,
    _merge_profiler_output,
    _valid_bbox,
    infer_spatial_bbox,
    infer_temporal_range,
)

LOGGER = logging.getLogger("crawlers.invenio.transformer")
csv.field_size_limit(2**31 - 1)  # research CSVs can hold very large text cells

# Whole files are profiled. The first HEAD_ROWS rows are also kept for the record's
# preview sample and for the column-name fallback heuristics.
HEAD_ROWS = 500
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(200 * 1024 * 1024)))
SPREADSHEET_EXTENSIONS = {"xlsx", "xls"}
# Spreadsheets are loaded into memory whole, and pandas inflates them several-fold.
MAX_SPREADSHEET_BYTES = 25 * 1024 * 1024


# Downloads run concurrently across worker jobs, but each profiler run holds the
# sample, the profiler's models and intermediate frames in memory. Unbounded, the
# worker's 10 concurrent jobs get it OOM-killed inside Docker's default memory.
PROFILER_SLOTS = asyncio.Semaphore(int(os.getenv("PROFILER_CONCURRENCY", "2")))

# Research tables can be extremely wide (CaltechDATA has CSVs with 38k columns, e.g.
# gene-by-sample matrices). Per-column profiling of those exhausts memory, so only the
# first columns are profiled; every column name stays searchable via attribute_keywords.
MAX_PROFILED_COLUMNS = int(os.getenv("MAX_PROFILED_COLUMNS", "300"))


class Unprofilable(ValueError):
    """A file that can't be profiled for a reason retrying won't change: the job counts as done
    and the file stays findable through its record's metadata."""


class TooLarge(Unprofilable):
    """A file over a size cap."""


class NotTabular(Unprofilable):
    """A file that isn't a table we can read: a database (its tables are read instead) or binary
    bytes under a text extension. Parsed as CSV it became one "column" named after its header bytes."""


# Control characters (other than tab, newlines, form feed) above this share of a file's first
# characters mean it isn't text. NUL bytes alone are enough.
MAX_CONTROL_SHARE = 0.01
TEXT_CHECK_CHARS = 64 * 1024


@dataclass
class Table:
    """A file normalized for profiling: UTF-8, comma-separated, at most MAX_PROFILED_COLUMNS.

    atlas-profiler streams a CSV path over the whole file (row count, per-column
    stats, exact date and lat/long ranges), but only recognizes `,` or `.tsv` tab
    separators and plain UTF-8. Normalizing once lets every format (semicolons,
    Windows-1252, BOMs, spreadsheets, zip members) take that whole-file path.
    """

    path: Path
    headers: list[str]           # every original column name
    head_rows: list[dict[str, str]]  # first HEAD_ROWS rows, profiled columns only
    total_columns: int
    rows: int
    bytes: int
    geo_bbox: list[float] | None = None  # from GeoParquet metadata or a shapefile/GeoJSON extent
    value_labels: dict[str, dict[str, str]] | None = None  # stored in the file (Stata)
    geometry_type: str | None = None
    units: dict[str, str] | None = None  # column -> unit, from the header rows under the names
    region: dict[str, Any] | None = None  # where the table sits in its sheet (crawlers.invenio.regions)
    documentation: list[tuple[str, bytes]] | None = None  # ReadMe / codebook sheets of the same workbook

    def stats(self) -> SampleStats:
        return SampleStats(sample_path=self.path, bytes_written=self.bytes, newline_count=self.rows,
                           truncated_by_rows=False, truncated_by_bytes=False)


# Written-out missing values, blanked during normalization: exactly pandas' default
# na_values, so whole-file profiling treats them like the earlier pandas-based path did.
# Without this, literal "NULL" in 5-15% of a DHL file's rows turned numeric columns into
# text. Domain codes such as -99 or "." are left alone; they can be real values.
MISSING_TOKENS = frozenset({"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND",
                            "1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null"})


# Rows scanned for the header: titles, captions and notes above it are skipped.
HEADER_SCAN_ROWS = 50


def _filled(row) -> int:
    return sum(1 for v in row if v is not None and str(v).strip() not in ("", "nan", "None"))


def header_row(rows: list[list[Any]]) -> int:
    """Index of the header among a file's first rows: titles, captions and notes above it are skipped.

    Survey and spreadsheet exports often start with a title, a caption or notes ("Municipios de
    la Cartografía...", "Table S1: ..."), and the real header comes a few rows down; read from row 1,
    the columns came out as Unnamed / _duplicated_ and the header became a data row.

    A row is dense when it fills at least 75% of the table's typical width (the most common number
    of filled cells). A dense first row is always the header, even an all-numeric one (years), so
    ordinary files are untouched. Otherwise the header is the first dense row, or the row just above
    it when that one is only a cell short (a header with an empty first cell over full data rows).
    """
    widths = [_filled(r) for r in rows[:HEADER_SCAN_ROWS]]
    multi = [w for w in widths if w >= 2]
    if not multi:
        return 0
    typical = max(set(multi), key=lambda w: (multi.count(w), w))
    dense = max(2, -(-3 * typical // 4))  # ceil(0.75 * typical)
    first = next((i for i, w in enumerate(widths) if w >= dense), 0)
    if first > 0 and widths[first - 1] >= max(2, typical - 1):
        return first - 1
    return first


def _clean_name(name: Any) -> str:
    """A column name with non-breaking and other odd spaces made plain ("city\xa0" -> "city")."""
    return " ".join(str(name).replace("\xa0", " ").split()) if name is not None else ""


def _write_table(header: list[str], records, out: Path) -> Table:
    """Write rows to `out` as normalized CSV, keeping the first MAX_PROFILED_COLUMNS columns."""
    header = [_clean_name(h) for h in header]
    kept = [str(h) for h in header[:MAX_PROFILED_COLUMNS]]
    width, head_rows, count = len(kept), [], 0
    with open(out, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(kept)
        for row in records:
            values = [("" if v is None or str(v).strip() in MISSING_TOKENS else str(v)) for v in row[:width]]
            if not any(v.strip() for v in values):
                continue  # blank lines
            values += [""] * (width - len(values))
            writer.writerow(values)
            if len(head_rows) < HEAD_ROWS:
                head_rows.append(dict(zip(kept, values)))
            count += 1
    return Table(path=out, headers=[str(h) for h in header], head_rows=head_rows, total_columns=len(header),
                 rows=count, bytes=out.stat().st_size)


# Rows of a sheet the region detector reads; the table itself is then streamed whole.
REGION_SCAN_ROWS = 200


def _cell(v: Any) -> str:
    return "" if v is None or (isinstance(v, float) and v != v) else str(v)


def _part_header(rows: list[list[str]], part: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    """Column names from the part's name row (column_1... for a table with no header) and units
    from the header rows under it ("nm", "%"), kept as column metadata, never as data."""
    cols = _part_cols(part)
    get = lambda r, c: _cell(rows[r][c]).strip() if r < len(rows) and c < len(rows[r]) else ""
    if part.get("name_row") is None:
        return [f"column_{i + 1}" for i in range(len(cols))], {}
    names = [get(part["name_row"], c) for c in cols]
    units = {}
    for i, c in enumerate(cols):
        unit = " ".join(v for v in (get(r, c) for r in part.get("unit_rows") or []) if v)
        if names[i] and any(ch.isalnum() or ch == "%" for ch in unit):  # not a bare "-"
            units[_clean_name(names[i])] = unit
    return names, units


def _part_cols(part: dict[str, Any]) -> list[int]:
    """The part's columns: its range, or its list when empty columns between were dropped."""
    return part.get("col_list") or list(range(part["cols"][0], part["cols"][1] + 1))


def _part_rows(rows, part: dict[str, Any], first_row: int = 0):
    """The part's data rows (under its header, within its columns); `rows` may be a stream that
    starts at sheet row `first_row`. A part whose end wasn't seen runs to the end of the sheet."""
    cols = _part_cols(part)
    start = max(part.get("header_rows") or [part["rows"][0] - 1]) + 1
    end = part["rows"][1]
    skip = set(part.get("caption_rows") or [])
    for i, row in enumerate(rows, first_row):
        if i < start or i in skip:
            continue
        if end is not None and i > end:
            break
        yield [_cell(row[c]) if c < len(row) else "" for c in cols]


def _sheet_rows(frame: pd.DataFrame) -> list[list[str]]:
    return [[_cell(v) for v in r] for r in frame.itertuples(index=False, name=None)]


def _doc_bytes(name: str, rows: list[list[str]]) -> tuple[str, bytes]:
    """A ReadMe / codebook sheet as a CSV document for the documentation path (value labels)."""
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return f"{name}.csv", buf.getvalue().encode("utf-8")


def detect_regions(rows: list[list[str]], sheet: str = "", file_name: str = "") -> dict[str, Any]:
    """regions.detect on the first REGION_SCAN_ROWS rows; on any failure, the density rule's header
    (b0b8d42) over the whole sheet."""
    head = rows[:REGION_SCAN_ROWS]
    try:
        return regions.detect(head, sheet, file_name)
    except Exception as exc:  # the detector never breaks ingestion
        LOGGER.warning("Region detection failed on %s %s: %r; using the header-density rule", file_name, sheet, exc)
        start = header_row(head)
        width = max((len(r) for r in head), default=1)
        return {"kind": "data", "skipped_small": 0, "fallback": True, "tables": [
            {"rows": [start, None], "cols": [0, max(0, width - 1)], "header_rows": [start], "name_row": start,
             "unit_rows": [], "group_rows": [], "caption_rows": list(range(start)), "group": None, "dataset": True}]}


def region_summary(result: dict[str, Any], parts: list[dict[str, Any]], rows: list[list[str]],
                   sheet: str | None = None, sheets: int | None = None) -> dict[str, Any]:
    """What the profile says about where its table came from: sheet, region, parts, caption,
    and the small tables next to it that weren't profiled."""
    first = parts[0]
    captions = []
    for part in parts:
        for r in part.get("caption_rows") or []:
            text = " ".join(_cell(v).strip() for v in rows[r][part["cols"][0]:part["cols"][1] + 1] if _cell(v).strip()) \
                if r < len(rows) else ""
            if text and text not in captions:
                captions.append(text)
    others = sum(1 for t in result["tables"] if t.get("dataset")) - len(parts)
    summary = {"rows": first["rows"], "cols": first["cols"], "header_rows": first.get("header_rows") or [],
               "parts": len(parts), "caption": " | ".join(captions)[:500],
               "small_tables_skipped": result.get("skipped_small", 0), "other_tables": max(0, others)}
    if sheet is not None:
        summary.update(sheet=sheet, sheets=sheets)
    if result.get("fallback"):
        summary["fallback"] = "header density rule"
    return summary


def main_parts(result: dict[str, Any], any_kind: bool = False) -> list[dict[str, Any]]:
    """The sheet's main dataset: its biggest table, or every part of its biggest same-schema group.
    any_kind: on a documentation sheet too (a workbook that is only a codebook is still indexed)."""
    tables = [t for t in result["tables"] if t.get("dataset") or (any_kind and t.get("kind") == "table")]
    if not tables:
        return []
    first = tables[0]
    if first.get("group") is None:
        return [first]
    return [t for t in tables if t.get("group") == first["group"]]


def sheet_datasets(result: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Every dataset of a sheet, main first: a table, or the parts of a same-schema group."""
    out, groups = [], {}
    for t in result["tables"]:
        if not t.get("dataset"):
            continue
        if t.get("group") is None:
            out.append([t])
        elif t["group"] in groups:
            groups[t["group"]].append(t)
        else:
            groups[t["group"]] = [t]
            out.append(groups[t["group"]])
    return out


def _write_parts(sources: list[tuple[Any, dict[str, Any]]], out: Path, head: list[list[str]] | None = None,
                 names: list[str] | None = None, orders: list[list[int]] | None = None,
                 tags: list[str] | None = None) -> Table:
    """Write a dataset (one table, or same-schema parts one after another) as the normalized table.
    `sources` pairs each part with its sheet's rows, or with a callable that reopens the file's rows
    (then `head`, the file's first rows, gives the header). `names` replaces the first part's column
    names, `orders` puts each part's columns in the first part's order, and `tags` adds a "sheet"
    column saying which part each row came from (workbook_datasets)."""
    rows0, part0 = sources[0]
    first, units = _part_header(rows0 if isinstance(rows0, list) else head or [], part0)
    if names is not None:
        units = {_clean_name(n): units[_clean_name(f)] for n, f in zip(names, first) if _clean_name(f) in units}
    names = names or first

    def records():
        for i, (rows, part) in enumerate(sources):
            for row in _part_rows(rows if isinstance(rows, list) else rows(), part):
                if orders:
                    row = [row[j] for j in orders[i]]
                yield row + [tags[i]] if tags else row

    table = _write_table(names + (["sheet"] if tags else []), records(), out)
    table.units = units or None
    return table


ENCODING_SAMPLE_BYTES = 4 * 1024 * 1024


# Legacy encodings seen in repository uploads; the Mexico census catalogs of one
# UltraViolet record use all three (í is 0xED, 0x92 and 0xA1 respectively).
LEGACY_ENCODINGS = ("cp1252", "mac_roman", "cp850")


def _letter_score(text: str) -> int:
    """Non-ASCII characters that are letters inside words ("Cartografía"), minus the
    ones that aren't ("Cartograf’a", "Cartograf¡a")."""
    score = 0
    for i, ch in enumerate(text):
        if ord(ch) < 128:
            continue
        inside = 0 < i < len(text) - 1 and text[i - 1].isalpha() and text[i + 1].isalpha()
        score += 1 if ch.isalpha() and inside else -1 if inside else 0
    return score


def guess_encoding(head: bytes) -> str:
    """UTF-8 when the sample decodes as UTF-8 (a character cut at the sample's end
    allowed), else the legacy encoding whose decoding reads most like words.
    Decoding as UTF-8 with replacement indexed "Cartografía" as "Cartograf\ufffda"."""
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"  # Windows "Unicode text" exports; read as UTF-8 they are full of NULs
    try:
        head.decode("utf-8")
        return "utf-8-sig"
    except UnicodeDecodeError as exc:
        if exc.start >= len(head) - 3:
            return "utf-8-sig"
    scores = {enc: _letter_score(head.decode(enc, errors="replace")) for enc in LEGACY_ENCODINGS}
    return max(LEGACY_ENCODINGS, key=lambda enc: scores[enc])  # ties keep cp1252


def _open_text(path: Path, extension: str):
    """Text handle on a delimited file, decompressing .gz; BOMs dropped, the encoding
    guessed from the first bytes, and bytes still undecodable replaced."""
    opener = gzip.open if extension.endswith(".gz") else open
    with opener(path, "rb") as fh:
        encoding = guess_encoding(fh.read(ENCODING_SAMPLE_BYTES))
    return opener(path, "rt", encoding=encoding, errors="replace", newline="")


def _parquet_rows(path: Path, columns: list[str]):
    """Rows of a Parquet file as tuples, a row group batch at a time (never all in memory)."""
    import pyarrow.parquet as pq

    for batch in pq.ParquetFile(path).iter_batches(batch_size=50_000, columns=columns):
        yield from zip(*(column.to_pylist() for column in batch.columns))


# Index columns pandas/Dask write into Parquet (__index_level_0__, __null_dask_index__):
# not data, and their presence in only some parts would split a table's schema.
_INDEX_ARTIFACT = re.compile(r"^__.*__$")


def parquet_columns(names: list[str]) -> list[str]:
    return [n for n in names if not _INDEX_ARTIFACT.match(n)]


def geoparquet_bbox(schema_metadata: dict | None) -> list[float] | None:
    """The primary geometry column's bbox from GeoParquet metadata, when in lon/lat.

    GeoParquet: a missing "crs" means OGC:CRS84; an explicit null means unknown.
    """
    try:
        geo = json.loads((schema_metadata or {}).get(b"geo") or b"null")
        column = geo["columns"][geo.get("primary_column") or next(iter(geo["columns"]))]
        bbox = [float(v) for v in column["bbox"][:4]] if len(column["bbox"]) == 4 else None
    except (TypeError, ValueError, KeyError, StopIteration):
        return None
    if "crs" in column:
        crs = column["crs"]
        ident = (crs or {}).get("id") or {} if isinstance(crs, dict) else {}
        lonlat = (ident.get("authority"), str(ident.get("code"))) in {("EPSG", "4326"), ("OGC", "CRS84")}
        if not lonlat and crs not in ("OGC:CRS84", "EPSG:4326"):
            return None
    return bbox if bbox and _valid_bbox(bbox) else None


def normalize_table(raw: Path, extension: str, name: str = "") -> Table:
    """Normalize a whole delimited file (plain or .gz), a Parquet file, or the first data sheet of a
    workbook. Delimited files and sheets keep only their main table (crawlers.invenio.regions).
    Workbooks with 2+ data sheets, loose or in zips, take profile_workbook instead."""
    out = Path(tempfile.NamedTemporaryFile(delete=False, suffix=".csv").name)
    if extension in READERS:  # shapefile, GeoJSON, Stata (crawlers/invenio/formats.py)
        read = READERS[extension](raw)
        table = _write_table(read.header, read.rows, out)
        table.geo_bbox, table.value_labels, table.geometry_type = read.bbox, read.value_labels, read.geometry_type
        return table
    if extension == "parquet":
        import pyarrow.parquet as pq

        schema = pq.ParquetFile(raw).schema_arrow
        header = parquet_columns(schema.names)
        table = _write_table(header, _parquet_rows(raw, header[:MAX_PROFILED_COLUMNS]), out)
        table.geo_bbox = geoparquet_bbox(schema.metadata)
        return table
    if extension in SPREADSHEET_EXTENSIONS:
        # Workbooks often start with a title, ReadMe or codebook sheet and keep the data on a
        # later one (CaltechDATA): the first data sheet is profiled, the doc sheets become its
        # documentation. Workbooks with 2+ data sheets take profile_workbook instead (one job).
        sheets = workbook_sheets(raw, extension, name)
        data = [s for s in sheets if s[2]["kind"] == "data"]
        docs_only = not data
        data = data or [s for s in sheets if s[2]["tables"]]  # only a codebook: index it, as before
        if not data:
            return _write_table([], [], out)
        sheet, rows, result = data[0]
        parts = main_parts(result, any_kind=docs_only)
        if not parts:
            return _write_table([], [], out)
        table = _write_parts([(rows, p) for p in parts], out)
        table.region = region_summary(result, parts, rows, sheet, len(sheets))
        table.documentation = [_doc_bytes(f"{name}#{s}", r) for s, r, res in sheets
                               if res["kind"] == "doc" and s != sheet] or None
        return table
    if extension in DATABASE_EXTENSIONS:
        raise NotTabular("a database: its tables are profiled one by one, not the file as text")
    require_text(raw, extension)
    separator = detect_separator(raw, extension)
    # utf-8-sig drops a BOM; undecodable bytes (Windows-1252 uploads) are replaced.
    with _open_text(raw, extension) as fh:
        head = list(itertools.islice(csv.reader(fh, delimiter=separator), REGION_SCAN_ROWS))
    if not head:
        return _write_table([], [], out)
    result = detect_regions(head, "", name)
    parts = main_parts(result)
    if not parts:  # nothing but text: read it as before, from its header row
        start = header_row(head)
        parts = [{"rows": [start, None], "cols": [0, max(len(r) for r in head) - 1], "header_rows": [start],
                  "name_row": start, "unit_rows": [], "caption_rows": []}]

    def reopen():
        with _open_text(raw, extension) as fh:
            yield from csv.reader(fh, delimiter=separator)

    table = _write_parts([(reopen, p) for p in parts], out, head)
    table.region = region_summary(result, parts, head)
    return table


def workbook_sheets(raw: Path, extension: str, name: str = "") -> list[tuple[str, list[list[str]], dict[str, Any]]]:
    """(sheet name, rows, regions) for every non-empty sheet of a workbook, in order."""
    frames = pd.read_excel(raw, sheet_name=None, dtype=str, header=None,
                           engine="openpyxl" if extension == "xlsx" else "xlrd")
    sheets = []
    for sheet, frame in frames.items():
        rows = _sheet_rows(frame)
        if any(_filled(r) for r in rows):
            sheets.append((str(sheet), rows, detect_regions(rows, str(sheet), name)))
    return sheets


def require_text(raw: Path, extension: str) -> None:
    """Refuse a file whose first characters aren't text, before it's parsed as delimited text.

    Any format without a reader falls through to the CSV parser, so a binary file (a database,
    an image, a mislabelled upload) would otherwise be "profiled" as one column of header bytes.
    """
    with _open_text(raw, extension) as fh:
        head = fh.read(TEXT_CHECK_CHARS)
    controls = sum(1 for ch in head if ch < " " and ch not in "\t\r\n\x0b\x0c")
    if "\x00" in head or (head and controls / len(head) > MAX_CONTROL_SHARE):
        raise NotTabular(f".{extension} file isn't text ({controls} control characters in its first {len(head)})")


def copy_capped(source, out: Path, limit: int) -> Path:
    """Copy a binary stream to `out`, refusing files larger than `limit` bytes."""
    written = 0
    with open(out, "wb") as fh:
        while chunk := source.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                raise TooLarge(f"file is larger than the {limit}-byte limit")
            fh.write(chunk)
    return out


def load_local_table(path: Path, extension: str) -> Table:
    """Normalize a local file for profiling (tests, benchmarks)."""
    return normalize_table(Path(path), extension, Path(path).name)


def detect_separator(path: Path, extension: str) -> str:
    """Sniff the delimiter: repository CSVs are not always comma-separated (e.g. `;`
    from European locales). Falls back to the extension's default."""
    default = "\t" if extension.startswith("tsv") else ","
    with _open_text(path, extension) as fh:
        head = fh.read(64 * 1024)
    try:
        return csv.Sniffer().sniff(head, delimiters=",;\t|").delimiter
    except csv.Error:
        return default


def build_sample_csv(headers: list[str], rows: list[dict[str, str]], limit: int = 20) -> str:
    """Header + first rows, for AutoDDG (stored in MinIO, stripped from the search index)."""
    if not headers:
        return ""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=headers, extrasaction="ignore")
    writer.writeheader()
    for row in rows[:limit]:
        writer.writerow(row)
    return buffer.getvalue()


async def build_invenio_record(
    dataset_meta: dict[str, Any],
    max_sample_rows: int | None = None,
    max_sample_bytes: int | None = None,
    http_timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Download one InvenioRDM file, profile all of it, and return a catalog record.

    max_sample_rows / max_sample_bytes are accepted for the worker's call signature
    but no longer limit profiling: whole files are profiled (2026-10-13 decision).
    """
    if dataset_meta.get("zip_member"):
        async with PROFILER_SLOTS:
            return await asyncio.to_thread(profile_remote_member, dataset_meta)
    if dataset_meta.get("spectra"):
        return await build_spectra_record(dataset_meta, http_timeout_seconds)
    if dataset_meta.get("collection"):
        async with PROFILER_SLOTS:
            return await asyncio.to_thread(profile_remote_collection, dataset_meta)
    if dataset_meta.get("image_set"):
        return await asyncio.to_thread(profile_remote_image_set, dataset_meta)
    if (dataset_meta.get("file_extension") or "") in TIFF_EXTENSIONS:
        return await asyncio.to_thread(profile_remote_tiff, dataset_meta)

    extension = dataset_meta.get("file_extension") or ""
    raw = await download_file(dataset_meta, extension, http_timeout_seconds)
    try:
        # Normalizing and profiling are CPU-bound and synchronous; run them off the event
        # loop so the worker's other jobs keep downloading instead of timing out.
        async with PROFILER_SLOTS:
            return await asyncio.to_thread(profile_raw_file, raw, extension, dataset_meta)
    finally:
        raw.unlink(missing_ok=True)


async def download_file(dataset_meta: dict[str, Any], extension: str, http_timeout_seconds: float = 30.0) -> Path:
    """Download a record's file to a temporary path, refusing it past the size cap."""
    limit = MAX_SPREADSHEET_BYTES if extension in SPREADSHEET_EXTENSIONS else MAX_FILE_BYTES
    raw = Path(tempfile.NamedTemporaryFile(delete=False, suffix=f".{extension}").name)
    try:
        async with async_client(max(http_timeout_seconds, 120.0)) as client:
            async with client.stream("GET", dataset_meta["file_url"], headers={"Accept": "*/*"}) as response:
                response.raise_for_status()
                written = 0
                with open(raw, "wb") as fh:
                    async for chunk in response.aiter_bytes():
                        written += len(chunk)
                        if written > limit:
                            raise TooLarge(f"file is larger than the {limit}-byte limit")
                        fh.write(chunk)
    except BaseException:
        raw.unlink(missing_ok=True)
        raise
    return raw


def is_workbook_job(dataset_meta: dict[str, Any]) -> bool:
    """A workbook, loose or a member of a large zip: routed like a database (one job, maybe several
    records), since only the file shows whether it holds one data sheet or many."""
    return (dataset_meta.get("file_extension") in SPREADSHEET_EXTENSIONS and bool(dataset_meta.get("file_url"))
            and not dataset_meta.get("member_group"))


async def build_workbook_records(dataset_meta: dict[str, Any], http_timeout_seconds: float = 30.0,
                                 **_unused) -> list[dict[str, Any]]:
    """A workbook: one record from its data sheet (the normal path), or, with 2+ data sheets,
    one record per dataset (profile_workbook). A download failure raises (the job is retried)."""
    extension = dataset_meta.get("file_extension") or "xlsx"
    if dataset_meta.get("zip_member"):
        try:
            async with PROFILER_SLOTS:
                return await asyncio.to_thread(profile_remote_workbook_member, dataset_meta)
        except Unprofilable as exc:  # over the cap or not a workbook: final, like a database member
            return [too_large_database_record(dataset_meta, str(exc))]
    try:
        raw = await download_file(dataset_meta, extension, http_timeout_seconds)
    except TooLarge as exc:
        return [too_large_database_record(dataset_meta, str(exc))]
    try:
        async with PROFILER_SLOTS:
            return await asyncio.to_thread(profile_workbook_file, raw, extension, dataset_meta)
    except Exception as exc:  # unreadable workbook: findable through the record's metadata
        LOGGER.warning("Workbook %s not profiled: %r", dataset_meta.get("dataset_id"), exc)
        return [too_large_database_record(dataset_meta, repr(exc))]
    finally:
        raw.unlink(missing_ok=True)


def profile_workbook_file(raw: Path, extension: str, dataset_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect first, then pick the path: at most one data sheet is the normal single-table path
    (that sheet's main table, wherever the sheet is), 2+ data sheets go to profile_workbook."""
    sheets = workbook_sheets(raw, extension, dataset_meta.get("file_key", ""))
    if data_sheet_count(sheets) <= 1:
        return [profile_raw_file(raw, extension, dataset_meta)]
    return profile_workbook(sheets, dataset_meta)


PERIOD_TOKEN = re.compile(r"(?:^|(?<=_))(\d{1,4})(?:_|$)")


def _schema_names(names: list[str]) -> list[str]:
    """Column names as they compare across sheets: without the period token that every numbered
    column shares ("01_MOT_M" -> "MOT_M" on sheet 01, "MOT_M" on sheet 02: one sheet per year).
    Unchanged when the numbers differ within the sheet (05_No_Farms, 06_No_Farms: real columns)."""
    tokens = {m.group(1) for n in names for m in [PERIOD_TOKEN.search(n.strip())] if m}
    if len(tokens) != 1 or sum(1 for n in names if PERIOD_TOKEN.search(n.strip())) * 2 < len(names):
        return names
    stripped = [PERIOD_TOKEN.sub("", n.strip(), count=1) or n for n in names]
    return stripped if len({n.casefold() for n in stripped}) == len(stripped) else names


def workbook_datasets(sheets: list[tuple[str, list[list[str]], dict[str, Any]]]) -> list[dict[str, Any]]:
    """Every dataset on a workbook's data sheets. Datasets with the same columns, on one sheet or
    across sheets (Figure 2b ... 2f), are one dataset with parts, so a workbook doesn't flood search
    with near-identical results. Same columns in another order, or one sheet per year whose names
    carry the year ("01_MOT_M", "02_MOT_M"), are the same dataset too: their parts are written in the
    first part's column order, and a "sheet" column keeps each row's year when the names had it."""
    datasets, by_schema = [], {}
    for sheet, rows, result in sheets:
        if result["kind"] != "data":
            continue
        for parts in sheet_datasets(result):
            raw = _part_header(rows, parts[0])[0]
            names = _schema_names(raw)
            folded = [n.strip().casefold() for n in names]
            unique = len(set(folded)) == len(folded)
            schema = None if parts[0].get("name_row") is None or len(folded) < 2 else \
                tuple(sorted(folded)) if unique else ("in order",) + tuple(folded)
            entry = by_schema.get(schema) if schema else None
            if entry is None:
                entry = {"parts": [], "result": result, "rows": rows, "names": names, "folded": folded,
                         "orders": [], "renamed": False}
                datasets.append(entry)
                if schema:
                    by_schema[schema] = entry
            order = [folded.index(n) for n in entry["folded"]] if unique else list(range(len(folded)))
            entry["renamed"] |= names != raw
            entry["orders"] += [order] * len(parts)
            entry["parts"] += [(sheet, rows, p) for p in parts]
    for entry in datasets:
        entry["sheets"] = list(dict.fromkeys(sheet for sheet, _, _ in entry["parts"]))
        names = entry["sheets"]
        entry["label"] = names[0] if len(names) == 1 else f"{names[0]} ... {names[-1]}"
    return datasets


def workbook_table(entry: dict[str, Any], sheets: list[tuple[str, list[list[str]], dict[str, Any]]],
                   docs: list[tuple[str, bytes]]) -> Table:
    """One workbook dataset (workbook_datasets) as the normalized table."""
    out = Path(tempfile.NamedTemporaryFile(delete=False, suffix=".csv").name)
    reordered = any(order != sorted(order) for order in entry["orders"])
    tagged = entry["renamed"] and len(entry["sheets"]) > 1
    try:
        table = _write_parts([(rows, p) for _, rows, p in entry["parts"]], out,
                             names=entry["names"] if tagged else None,
                             orders=entry["orders"] if reordered else None,
                             tags=[sheet for sheet, _, _ in entry["parts"]] if tagged else None)
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    table.region = region_summary(entry["result"], [p for _, _, p in entry["parts"]], entry["rows"],
                                  entry["label"], len(sheets))
    table.documentation = docs or None
    return table


def workbook_docs(sheets: list[tuple[str, list[list[str]], dict[str, Any]]], key: str) -> list[tuple[str, bytes]]:
    """ReadMe and codebook sheets as documentation (value labels); they aren't indexed themselves."""
    return [_doc_bytes(f"{key}#{s}", r) for s, r, res in sheets if res["kind"] == "doc"]


def data_sheet_count(sheets: list[tuple[str, list[list[str]], dict[str, Any]]]) -> int:
    return sum(1 for _, _, res in sheets if res["kind"] == "data")


def profile_workbook(sheets: list[tuple[str, list[list[str]], dict[str, Any]]],
                     dataset_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """A workbook with 2+ data sheets: one record per dataset (workbook_datasets), linked to the
    workbook. ReadMe and codebook sheets are every record's documentation."""
    workbook_id, key = dataset_meta["dataset_id"], dataset_meta.get("file_key", "")
    docs = workbook_docs(sheets, key)
    records = []
    for entry in workbook_datasets(sheets):
        table = None
        try:
            table = workbook_table(entry, sheets, docs)
            first = entry["parts"][0][2]
            digest = hashlib.sha1(f"{entry['sheets']}|{first['rows']}|{first['cols']}".encode()).hexdigest()[:12]
            meta = {**dataset_meta, "dataset_id": f"{workbook_id}:{digest}", "file_key": f"{key}#{entry['label']}"}
            headers, rows, output, errors = profile_table(table)
            record = assemble_record(meta, table, headers, rows, output, errors)
            record["archive_dataset_id"] = workbook_id
            record["source_record"]["workbook"] = {
                "file_key": key, "sheets": entry["sheets"], "data_sheets": data_sheet_count(sheets),
                "doc_sheets": len(docs),
                "parts": [{"sheet": sheet, "rows": p["rows"], "cols": p["cols"]} for sheet, _, p in entry["parts"]][:100]}
            records.append(record)
        except Exception as exc:
            LOGGER.warning("Skipping %s in workbook %s: %r", entry["label"], key, exc)
        finally:
            if table is not None:
                table.path.unlink(missing_ok=True)
    return records


def profile_remote_tiff(dataset_meta: dict[str, Any]) -> dict[str, Any]:
    """A raster (GeoTIFF) or image (TIFF) record from the file's header, read in place."""
    from crawlers.invenio.archives import open_remote_file

    with open_remote_file(dataset_meta["file_url"], dataset_meta["file_size"]) as fh:
        tags = read_tiff_header(fh)
    return tiff_record(dataset_meta, tags)


def profile_remote_collection(dataset_meta: dict[str, Any]) -> dict[str, Any]:
    """A collection's sampled members as a table (one row per file), profiled like any table."""
    from crawlers.invenio import collections as member_collections

    coll = dataset_meta["collection"]
    kind, read = coll["kind"], member_collections.READERS[coll["kind"]]
    zips = coll.get("zips") or [{"url": dataset_meta["file_url"], "size": dataset_meta["file_size"]}]
    by_zip: dict[int, list[str]] = {}
    for sample in coll["samples"]:
        k, name = (sample["zip"], sample["member"]) if isinstance(sample, dict) else (0, sample)
        by_zip.setdefault(k, []).append(name)
    rows: list[dict[str, Any]] = []
    for k, names in by_zip.items():
        try:
            with open_remote_zip(zips[k]["url"], zips[k]["size"]) as zf:
                for name in names:
                    try:
                        with zf.open(name) as fh:
                            rows.append(read(fh, name))
                    except Exception as exc:
                        LOGGER.info("Skipping %s: %r", name, exc)
        except Exception as exc:
            LOGGER.info("Skipping zip %s: %r", zips[k].get("file_key"), exc)
    if not rows:
        raise ValueError(f"no readable member in the {kind} sample")
    header = list(dict.fromkeys(key for row in rows for key in row))
    table = _write_table(header, [tuple("" if row.get(h) is None else row.get(h) for h in header) for row in rows],
                         Path(tempfile.NamedTemporaryFile(delete=False, suffix=".csv").name))
    try:
        columns, prow, output, errors = profile_table(table)
        label = member_collections.LABELS[kind]
        extra = [f"{coll['total']} {label}"]
        extra += list((coll.get("from_names") or {}).get("variables", {}))[:20]
        for key in ("language", "libraries", "script", "format"):
            extra += sorted({part.strip() for row in rows for part in str(row.get(key) or "").split(",") if part.strip()})[:30]
        output["attribute_keywords"] = list(output.get("attribute_keywords") or columns) + extra
        if kind == "point_clouds":
            # The sampled tiles' extent, reprojected (the LAS header's GeoKeys give the CRS).
            box = None
            for row in rows:
                if row.get("epsg"):
                    native = [row["min_x"], row["min_y"], row["max_x"], row["max_y"]]
                    lonlat = to_lonlat(native, f"EPSG:{row['epsg']}")
                    box = lonlat if box is None else (_union_bbox(box, lonlat) if lonlat else box)
            table.geo_bbox, table.geometry_type = box, ("point cloud" if box else None)
        record = assemble_record(dataset_meta, table, columns, prow, output, errors)
    finally:
        table.path.unlink(missing_ok=True)
    record["profiler_metadata"]["collection"] = {
        "kind": kind, "total": coll["total"], "sampled": len(rows),
        "folders": dict(list((coll.get("folders") or {}).items())[:20]), **(coll.get("from_names") or {})}
    if kind == "point_clouds":
        record["profiler_metadata"]["collection"]["points_sampled"] = sum(int(r.get("points") or 0) for r in rows)
    return record


def profile_remote_image_set(dataset_meta: dict[str, Any]) -> dict[str, Any]:
    """One record for a zip's TIFF images, from a spread-out sample of their headers."""
    image_set = dataset_meta["image_set"]
    # One zip ("samples" are member names) or a record's many zips ({"zip": k, "member": name}).
    zips = image_set.get("zips") or [{"url": dataset_meta["file_url"], "size": dataset_meta["file_size"]}]
    by_zip: dict[int, list[str]] = {}
    for sample in image_set["samples"]:
        k, name = (sample["zip"], sample["member"]) if isinstance(sample, dict) else (0, sample)
        by_zip.setdefault(k, []).append(name)
    sampled: list[dict[str, Any]] = []
    for k, names in by_zip.items():
        try:
            with open_remote_zip(zips[k]["url"], zips[k]["size"]) as zf:
                for name in names:
                    try:
                        with zf.open(name) as fh:
                            sampled.append(read_tiff_header(fh))
                    except Exception as exc:  # one unreadable image doesn't sink the set
                        LOGGER.info("Skipping image %s: %r", name, exc)
        except Exception as exc:
            LOGGER.info("Skipping zip %s: %r", zips[k].get("file_key"), exc)
    if not sampled:
        raise ValueError("no readable TIFF header in the sample")
    record = tiff_record(dataset_meta, sampled[0])
    pm = record["profiler_metadata"]
    boxes = [b for b in (tiff_bbox(t)[1] for t in sampled) if b]
    bbox = boxes[0] if boxes else None
    for b in boxes[1:]:
        bbox = _union_bbox(bbox, b)
    sizes = sorted({f"{t.get('width')} x {t.get('height')}" for t in sampled})
    pm["raster"].update({"images": image_set["total"], "sampled": len(sampled), "sizes": sizes[:10],
                         "folders": image_set.get("folders"), "georeferenced": len(boxes)})
    pm["raster"].pop("datetime", None)  # one sample's time isn't the set's
    kind = "raster" if boxes else "image"
    pm["types"] = record["types"] = [kind]
    pm["spatial_bbox"] = bbox
    if boxes:
        pm["geometry_type"] = "raster"
        record["spatial_coverage"] = {"label": "", "bbox": {"type": "envelope",
                                                            "coordinates": [[bbox[0], bbox[3]], [bbox[2], bbox[1]]]}}
    else:
        pm.pop("geometry_type", None)
        record.pop("spatial_coverage", None)
    # The first sample may lack georeferencing even when others have it: recompute the kind words.
    total = image_set["total"]
    rest = [k for k in pm["attribute_keywords"] if k not in ("GeoTIFF", "TIFF", "raster", "image")]
    pm["attribute_keywords"] = [f"{total} TIFF image{'s' if total != 1 else ''}", kind,
                                *(["GeoTIFF"] if boxes else []), *rest]
    if len(sizes) > 1:
        pm["attribute_keywords"] = [k for k in pm["attribute_keywords"] if not k.endswith(" pixels")] + sizes[:5]
    record["source_record"]["archive"] = {"file_key": dataset_meta.get("file_key"), "images": image_set["total"]}
    return record


def tiff_record(dataset_meta: dict[str, Any], tags: dict[str, Any]) -> dict[str, Any]:
    """No rows to profile: the size, bands, data type, CRS and extent describe a raster;
    the camera and capture time describe an image (a VLM description would come later)."""
    native, bbox = tiff_bbox(tags)
    epsg = tiff_epsg(tags)
    geo = native is not None
    bits = tags.get("bits_per_sample")
    bits = bits[0] if isinstance(bits, list) else bits
    sample_format = tags.get("sample_format")
    sample_format = sample_format[0] if isinstance(sample_format, list) else sample_format
    dtype = {1: "unsigned integer", 2: "signed integer", 3: "floating point"}.get(sample_format or 1, "")
    raster = {k: tags[k] for k in ("width", "height", "bands", "make", "model", "software", "datetime", "nodata")
              if tags.get(k) not in (None, "")}
    raster.update({"bits_per_sample": bits, "data_type": dtype, "epsg": epsg,
                   "crs_name": str(tags.get("geo_ascii") or "").strip("|") or None, "native_bbox": native})
    size = f"{tags.get('width')} x {tags.get('height')} pixels"
    keywords = ["GeoTIFF", "raster", size] if geo else ["TIFF", "image", size]
    keywords += [f"{tags.get('bands') or 1} band(s)", f"{bits}-bit {dtype}".strip()]
    keywords += [str(v) for v in (raster.get("crs_name"), tags.get("make"), tags.get("model")) if v]
    source_record = dataset_meta.get("record") or {}
    file_key = dataset_meta.get("file_key", "")
    record = {
        "id": dataset_meta["dataset_id"],
        "title": f"{source_record.get('title', '')}: {file_key}".strip(": "),
        "description": source_record.get("description", ""),
        "source": "InvenioRDM",
        "publisher": source_record.get("publisher", ""),
        "download_url": dataset_meta.get("file_url"),
        "landing_url": source_record.get("landing_url"),
        "source_record": {**source_record, "file_key": file_key, "file_size": dataset_meta.get("file_size")},
        "types": ["raster" if geo else "image"],
        "temporal_coverage": {"start": None, "end": None},
        "profiler_metadata": {"types": ["raster" if geo else "image"], "columns": [], "nb_columns": tags.get("bands"),
                              "attribute_keywords": keywords, "raster": raster, "spatial_bbox": bbox,
                              **({"geometry_type": "raster"} if geo else {})},
        "errors": [],
    }
    if bbox:
        record["spatial_coverage"] = {"label": "", "bbox": {"type": "envelope",
                                                            "coordinates": [[bbox[0], bbox[3]], [bbox[2], bbox[1]]]}}
    return record


async def build_spectra_record(dataset_meta: dict[str, Any], http_timeout_seconds: float = 30.0) -> dict[str, Any]:
    """One record for a record's spectrum files: a row per spectrum, from its header."""
    headers = []
    async with async_client(max(http_timeout_seconds, 120.0)) as client:
        for spectrum in dataset_meta["spectra"]:
            response = await client.get(spectrum["url"], headers={"Accept": "*/*"})
            response.raise_for_status()
            content = response.content
            text = content.decode(guess_encoding(content), "replace")
            fields = read_jcamp_header(text)
            annotate_spectrum(text, fields)
            headers.append((spectrum["key"], fields))
    async with PROFILER_SLOTS:
        return await asyncio.to_thread(profile_spectra, headers, dataset_meta)


def annotate_spectrum(text: str, fields: dict[str, Any]) -> None:
    """Main peaks and material suggestions, as `_`-keys next to the header fields."""
    from crawlers.invenio.spectral_library import confidence, suggest

    xs, ys = spectrum_xy(text, fields)
    peaks = peak_positions(xs, ys, fields)
    fields["_PEAKS"] = ", ".join(str(round(x)) for x in peaks)
    fields["_PEAK_LIST"] = [round(x, 1) for x in peaks]
    infrared = fields.get("XUNITS", "").upper() in ("1/CM", "CM-1", "1/CM-1")
    matches = suggest(xs, ys) if infrared and xs else []
    if matches:
        fields["_MATERIAL"], score = matches[0]
        fields["_MATCH_SCORE"] = f"{score:.2f}"
        fields["_MATCH_CONFIDENCE"] = confidence(score)
        fields["_CANDIDATES"] = "; ".join(f"{name} ({s:.2f})" for name, s in matches[1:])


def profile_spectra(headers: list[tuple[str, dict[str, str]]], dataset_meta: dict[str, Any]) -> dict[str, Any]:
    read = read_spectra(headers)
    table = _write_table(read.header, read.rows, Path(tempfile.NamedTemporaryFile(delete=False, suffix=".csv").name))
    try:
        columns, rows, output, errors = profile_table(table)
        # The sample names ("Red Balloon (Fragment) Vulcanized Rubber?") are what
        # someone would search for; search reads attribute_keywords.
        titles = sorted({fields.get("TITLE", "") for _, fields in headers} - {""})
        # Only "confident" suggestions are searchable: against the conservators' reports
        # they were right (same or related material) for 22 of 24 spectra, "possible"
        # ones for 4 of 17 (eval ftir_materials, 2026-11-10).
        from crawlers.invenio.spectral_library import CONFIDENT

        materials = sorted({fields["_MATERIAL"] for _, fields in headers
                            if fields.get("_MATERIAL") and float(fields.get("_MATCH_SCORE") or 0) >= CONFIDENT})
        output["attribute_keywords"] = list(output.get("attribute_keywords") or columns) + titles + materials
        record = assemble_record(dataset_meta, table, columns, rows, output, errors)
        # One entry per spectrum, so a search for "a peak near 1720 and one near 610" means
        # the same spectrum (api/search.py, `peaks`).
        record["profiler_metadata"]["spectra"] = [
            {"file": key, "title": fields.get("TITLE", ""), "peaks": fields.get("_PEAK_LIST") or [],
             "suggested_material": fields.get("_MATERIAL"),
             "match_score": float(fields["_MATCH_SCORE"]) if fields.get("_MATCH_SCORE") else None}
            for key, fields in headers]
        return record
    finally:
        table.path.unlink(missing_ok=True)


def profile_raw_file(raw: Path, extension: str, dataset_meta: dict[str, Any]) -> dict[str, Any]:
    table = normalize_table(raw, extension, dataset_meta.get("file_key", ""))
    try:
        headers, rows, output, errors = profile_table(table)
        return assemble_record(dataset_meta, table, headers, rows, output, errors)
    finally:
        table.path.unlink(missing_ok=True)


def profile_table(table: Table) -> tuple[list[str], list[dict[str, str]], dict[str, Any], list[str]]:
    """Run atlas-profiler over the whole normalized file. Never raises.

    The profiler's CSV-path mode streams every row; if it fails (e.g. a malformed
    quote polars can't parse), the file is profiled in memory as a DataFrame instead,
    and only if that fails too does the record get a minimal profile plus an error.
    """
    headers, rows, errors = table.headers, table.head_rows, []
    options = dict(datamart_geo_data=geo_data(), geo_classifier=True, geo_classifier_threshold=0.5,
                   coverage=True, plots=False, include_sample=True)
    mode = "full-file"
    try:
        try:
            profiler_output = process_dataset(str(table.path), **options)
        except Exception as exc:
            LOGGER.warning("Full-file profiling failed (%r); profiling in memory instead", exc)
            mode = "in-memory"
            frame = pd.read_csv(table.path, dtype=str, keep_default_na=False, encoding_errors="replace",
                                on_bad_lines="skip")
            profiler_output = process_dataset(frame, **options)
        if not isinstance(profiler_output, dict):
            profiler_output = dict(profiler_output)
        profiler_output["profiling_mode"] = mode
        if table.total_columns > MAX_PROFILED_COLUMNS:
            profiler_output["nb_columns"] = table.total_columns
            profiler_output["attribute_keywords"] = headers
            profiler_output["columns_truncated"] = {"profiled": MAX_PROFILED_COLUMNS, "total": table.total_columns}
    except Exception as exc:
        LOGGER.exception("atlas-profiler execution failed")
        profiler_output = {
            "nb_rows": table.rows,
            "types": ["categorical"],
            "columns": [],
            "attribute_keywords": headers,
            "error": str(exc),
        }
        errors.append(f"profiler_error: {exc}")
    return headers, rows, profiler_output, errors


def assemble_record(dataset_meta: dict[str, Any], table: Table, headers: list[str],
                    rows: list[dict[str, str]], profiler_output: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    """Build the catalog record from a profiled table.

    Coverage comes from the whole file: the profiler's own ranges (exact over every
    row in full-file mode), then year columns and place names read over the whole
    column, and the column-name heuristics on the first rows only as a last resort.
    """
    source_record = dataset_meta.get("record") or {}
    full_file = profiler_output.get("profiling_mode") == "full-file"
    temporal_start, temporal_end = temporal_from_profiler(profiler_output, None if full_file else rows)
    if not temporal_start:
        temporal_start, temporal_end = temporal_from_year_columns(headers, rows, table.path)
    if not temporal_start:
        temporal_start, temporal_end = infer_temporal_range(headers, rows)
    inferred_bbox = infer_spatial_bbox(headers, rows)

    try:  # documentation never breaks profiling
        documented = {c: {"labels": labels, "source": "value labels in the file"}
                      for c, labels in (table.value_labels or {}).items()}
        docs = documentation_for(dataset_meta) + list(table.documentation or [])
        for column, found in value_labels(docs, headers).items():
            documented.setdefault(column, found)
        if documented:
            apply_value_labels(profiler_output, documented)
    except Exception as exc:
        LOGGER.info("Skipping documentation for %s: %r", dataset_meta.get("dataset_id"), exc)
    mark_identifier_columns(profiler_output, rows)
    # Search reads attribute_keywords, not the nested columns: value labels ("Widowed")
    # and identifier schemes ("ISBN") only become searchable once they're in it.
    for column in profiler_output.get("columns") or []:  # units from the header rows under the names
        if isinstance(column, dict) and (table.units or {}).get(column.get("name")):
            column["unit"] = table.units[column["name"]]
    terms = [t for c in profiler_output.get("columns") or []
             for t in (c.get("value_labels_text"), c.get("identifier_scheme"), c.get("unit")) if t]
    if table.region and table.region.get("caption"):
        terms.append(table.region["caption"])  # "Table S1: binding affinities" stays searchable
    if terms:
        profiler_output["attribute_keywords"] = list(profiler_output.get("attribute_keywords") or headers) + terms
    profiler_metadata = _merge_profiler_output(profiler_output, table.stats(), inferred_bbox, fallback_bbox=None)
    # ZIP codes before place names: a zip resolves to one place, a city name may not.
    # A layer's own extent (shapefile header, GeoJSON geometries) beats anything inferred from its columns.
    candidate_bbox = ((table.geo_bbox if table.geometry_type else None) or bbox_from_profiler(profiler_output)
                      or table.geo_bbox
                      or zip_bbox(profiler_output, rows, table.path)
                      or admin_bbox(profiler_output, rows, table.path) or inferred_bbox)
    real_bbox = [float(v) for v in candidate_bbox] if _valid_bbox(candidate_bbox) else None
    # _merge_profiler_output always fills a bbox (worst case the whole world); keep only a real one.
    profiler_metadata["spatial_bbox"] = real_bbox
    if table.geometry_type:
        profiler_metadata["geometry_type"] = table.geometry_type

    file_key = dataset_meta.get("file_key", "")
    record = {
        "id": dataset_meta["dataset_id"],
        "title": f"{source_record.get('title', '')}: {file_key}".strip(": "),
        "description": source_record.get("description", ""),
        "source": "InvenioRDM",
        "publisher": source_record.get("publisher", ""),
        "download_url": dataset_meta.get("file_url"),
        "landing_url": source_record.get("landing_url"),
        "source_record": {**source_record, "file_key": file_key, "file_size": dataset_meta.get("file_size"),
                          **({"regions": table.region} if table.region else {})},
        "sample": build_sample_csv(headers, rows),
        "types": profiler_metadata.get("types", []),
        "temporal_coverage": {"start": temporal_start, "end": temporal_end},
        "profiler_metadata": profiler_metadata,
        "errors": errors,
    }
    if real_bbox:
        record["spatial_coverage"] = {
            "label": "",
            "bbox": {
                "type": "envelope",
                "coordinates": [[real_bbox[0], real_bbox[3]], [real_bbox[2], real_bbox[1]]],
            },
        }
    return record


def member_table(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> tuple[Table, str]:
    """Extract one member (whole, within the size caps) and normalize it."""
    raw = _extract_member(archive, info)
    try:
        return normalize_table(raw, member_extension(info.filename), info.filename), member_extension(info.filename)
    finally:
        shutil.rmtree(raw.parent, ignore_errors=True)


def member_record(dataset_meta: dict[str, Any], archive_id: str, archive_key: str, info: zipfile.ZipInfo,
                  table: Table, ext: str, totals: dict[str, int]) -> dict[str, Any]:
    """Profile a member and build its catalog record, linked to its archive."""
    try:
        headers, rows, output, errors = profile_table(table)
        meta = {**dataset_meta, "dataset_id": member_dataset_id(archive_id, info.filename),
                "file_key": f"{archive_key}/{info.filename}", "file_extension": ext, "file_size": info.file_size}
        record = assemble_record(meta, table, headers, rows, output, errors)
    finally:
        table.path.unlink(missing_ok=True)
    record["archive_dataset_id"] = archive_id
    record["source_record"]["archive"] = {"file_key": archive_key, "member": info.filename, **totals}
    return record


def workbook_member_records(dataset_meta: dict[str, Any], archive_id: str, archive_key: str, archive: zipfile.ZipFile,
                            info: zipfile.ZipInfo, totals: dict[str, int], parent_id: str) -> list[dict[str, Any]]:
    """A workbook inside a zip, read like a loose one: its data sheet through the member path, or,
    with 2+ data sheets, one record per dataset (profile_workbook), linked to `parent_id` (the job
    that makes them, so a re-run removes datasets that disappeared)."""
    raw = _extract_member(archive, info)
    try:
        ext = member_extension(info.filename)
        sheets = workbook_sheets(raw, ext, info.filename)
        if data_sheet_count(sheets) <= 1:
            table = normalize_table(raw, ext, info.filename)
            return [member_record(dataset_meta, archive_id, archive_key, info, table, ext, totals)]
        meta = {**dataset_meta, "dataset_id": member_dataset_id(archive_id, info.filename),
                "file_key": f"{archive_key}/{info.filename}", "file_extension": ext, "file_size": info.file_size}
        records = profile_workbook(sheets, meta)
        for record in records:
            record["archive_dataset_id"] = parent_id
            record["source_record"]["archive"] = {"file_key": archive_key, "member": info.filename, **totals}
        return records
    finally:
        shutil.rmtree(raw.parent, ignore_errors=True)


def profile_remote_workbook_member(dataset_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """A workbook member of a large zip, read in place (only that member's bytes)."""
    archive = dataset_meta["archive"]
    with open_remote_zip(archive["url"], archive["size"]) as zf:
        info = zf.getinfo(dataset_meta["zip_member"])
        return workbook_member_records(dataset_meta, archive["dataset_id"], archive["file_key"], zf, info,
                                       {"tabular_members": archive["tabular_members"]}, dataset_meta["dataset_id"])


def profile_archive(path: Path, dataset_meta: dict[str, Any], *_unused) -> list[dict[str, Any]]:
    """Profile the tabular members of a local zip; one catalog record per member."""
    archive_id = dataset_meta["dataset_id"]
    archive_key = dataset_meta.get("file_key", Path(path).name)
    records, too_large = [], []
    with zipfile.ZipFile(path) as archive:
        members, total = select_archive_members(archive)
        totals = {"tabular_members": total, "profiled_members": len(members)}
        # Codebooks shipped inside the zip (UAE Open Data has one per table).
        zip_docs = [(i.filename, archive.read(i)) for i in archive.infolist()
                    if not i.is_dir() and is_documentation(i.filename) and i.file_size <= MAX_DOC_BYTES]
        dataset_meta = {**dataset_meta, "_archive_documentation": zip_docs}
        for info in members:
            try:
                if member_extension(info.filename) in DATABASE_EXTENSIONS:
                    raw = _extract_member(archive, info)
                    try:
                        records += profile_database(raw, dataset_meta, member_dataset_id(archive_id, info.filename),
                                                    f"{archive_key}/{info.filename}", archive_id)
                    finally:
                        shutil.rmtree(raw.parent, ignore_errors=True)
                    continue
                if member_extension(info.filename) in SPREADSHEET_EXTENSIONS:
                    records += workbook_member_records(dataset_meta, archive_id, archive_key, archive, info,
                                                       totals, archive_id)
                    continue
                records.append(member_record(dataset_meta, archive_id, archive_key, info,
                                             *member_table(archive, info), totals))
            except Unprofilable as exc:
                LOGGER.warning("Skipping archive member %s: %r", info.filename, exc)
                too_large.append((info, str(exc)))
            except Exception as exc:
                LOGGER.warning("Skipping archive member %s: %r", info.filename, exc)
    if not records and too_large and len(too_large) == len(members):
        # Nothing readable and nothing worth retrying (a 461 MB attribute table): the
        # members stay findable through the record's metadata, and the stamped doc
        # stops every later crawl from re-queuing the zip.
        records = [too_large_record(dataset_meta, archive_id, archive_key, info, reason) for info, reason in too_large]
    return records


def too_large_database_record(dataset_meta: dict[str, Any], reason: str) -> dict[str, Any]:
    """Metadata-only doc for a database over the size cap, linked to its job so the
    next crawl sees it as done (the 461 MB Real Estate Sales database)."""
    source_record = dataset_meta.get("record") or {}
    file_key = dataset_meta.get("file_key", "")
    return {
        "id": dataset_meta["dataset_id"],
        "title": f"{source_record.get('title', '')}: {file_key}".strip(": "),
        "description": source_record.get("description", ""),
        "source": "InvenioRDM",
        "download_url": dataset_meta.get("file_url"),
        "landing_url": source_record.get("landing_url"),
        "source_record": {**source_record, "file_key": file_key, "file_size": dataset_meta.get("file_size")},
        "archive_dataset_id": dataset_meta["dataset_id"],
        "profiling": None,
        "metrics": {},
        "errors": [f"not profiled: {reason}"],
    }


def too_large_record(dataset_meta: dict[str, Any], archive_id: str, archive_key: str, info: zipfile.ZipInfo,
                     reason: str) -> dict[str, Any]:
    source_record = dataset_meta.get("record") or {}
    file_key = f"{archive_key}/{info.filename}"
    return {
        "id": member_dataset_id(archive_id, info.filename),
        "title": f"{source_record.get('title', '')}: {file_key}".strip(": "),
        "description": source_record.get("description", ""),
        "source": "InvenioRDM",
        "download_url": dataset_meta.get("file_url"),
        "landing_url": source_record.get("landing_url"),
        "source_record": {**source_record, "file_key": file_key, "file_size": info.file_size,
                          "archive": {"file_key": archive_key, "member": info.filename}},
        "archive_dataset_id": archive_id,
        "profiling": None,
        "metrics": {},
        "errors": [f"not profiled: {reason}"],
    }


def profile_database(path: Path, dataset_meta: dict[str, Any], database_id: str, database_key: str,
                     parent_id: str | None = None) -> list[dict[str, Any]]:
    """One catalog record per table of a SQLite / SpatiaLite / GeoPackage database.

    Geometry columns aren't profiled; their extent (from the blob headers,
    reprojected) is the table's box. Records are linked to `parent_id` (the zip, or
    the database itself) so a re-run removes tables that disappeared.
    """
    tables = database_tables(path)
    records = []
    for name in tables:
        table = None
        try:
            read = read_database_table(path, name)
            out = Path(tempfile.NamedTemporaryFile(delete=False, suffix=".csv").name)
            table = _write_table(read.header, read.rows, out)
            table.geo_bbox, table.geometry_type = read.bbox, read.geometry_type
            headers, rows, output, errors = profile_table(table)
            meta = {**dataset_meta, "dataset_id": f"{database_id}:{hashlib.sha1(name.encode()).hexdigest()[:12]}",
                    "file_key": f"{database_key}#{name}", "file_extension": member_extension(database_key)}
            record = assemble_record(meta, table, headers, rows, output, errors)
            record["archive_dataset_id"] = parent_id or database_id
            record["source_record"]["database"] = {"file_key": database_key, "table": name, "tables": len(tables)}
            records.append(record)
        except Exception as exc:
            LOGGER.warning("Skipping database table %s in %s: %r", name, database_key, exc)
        finally:
            if table is not None:
                table.path.unlink(missing_ok=True)
    return records


def profile_database_job(dataset_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """A database job: a member of a large zip (read in place) or a loose file (downloaded)."""
    if dataset_meta.get("zip_member"):
        archive = dataset_meta["archive"]
        with open_remote_zip(archive["url"], archive["size"]) as zf:
            raw = _extract_member(zf, zf.getinfo(dataset_meta["zip_member"]))
    else:
        import httpx

        from crawlers.invenio.http import USER_AGENT, ssl_context

        folder = Path(tempfile.mkdtemp())
        raw = folder / f"database.{dataset_meta.get('file_extension') or 'sqlite'}"
        with httpx.Client(timeout=300, verify=ssl_context(), follow_redirects=True,
                          headers={"User-Agent": USER_AGENT, "Accept": "*/*"}) as client:
            with client.stream("GET", dataset_meta["file_url"]) as response:
                response.raise_for_status()
                copy_capped(_IterReader(response.iter_bytes()), raw, MAX_FILE_BYTES)
    try:
        return profile_database(raw, dataset_meta, dataset_meta["dataset_id"], dataset_meta["file_key"])
    finally:
        shutil.rmtree(raw.parent, ignore_errors=True)


class _IterReader:
    """A read() interface over an iterator of byte chunks (for copy_capped)."""

    def __init__(self, chunks):
        self._chunks, self._buffer = iter(chunks), b""

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self._buffer) < size:
            chunk = next(self._chunks, None)
            if chunk is None:
                break
            self._buffer += chunk
        data, self._buffer = (self._buffer, b"") if size < 0 else (self._buffer[:size], self._buffer[size:])
        return data


async def build_database_records(dataset_meta: dict[str, Any], **_unused) -> list[dict[str, Any]]:
    """Profile every table of a database file off the event loop."""
    async with PROFILER_SLOTS:
        return await asyncio.to_thread(profile_database_job, dataset_meta)


def profile_remote_member(dataset_meta: dict[str, Any], *_unused) -> dict[str, Any]:
    """Profile one member of a remote zip, reading only that member's bytes."""
    archive = dataset_meta["archive"]
    with open_remote_zip(archive["url"], archive["size"]) as zf:
        info = zf.getinfo(dataset_meta["zip_member"])
        table, ext = member_table(zf, info)
    totals = {"tabular_members": archive["tabular_members"]}
    return member_record(dataset_meta, archive["dataset_id"], archive["file_key"], info, table, ext, totals)


# --- split tables (grouped zip members) -------------------------------------------

LATITUDE = "http://schema.org/latitude"
LONGITUDE = "http://schema.org/longitude"
DATETIME = "http://schema.org/DateTime"
# Parts of a group in a format without footer statistics (CSV, spreadsheets) are
# fully profiled, at most this many per schema; the others only add to the row count.
MAX_GROUP_FULL_PROFILES = int(os.getenv("MAX_GROUP_FULL_PROFILES", "5"))


def _extract_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> Path:
    """Copy a member into a fresh temp directory (the caller removes it). A shapefile
    brings its sidecars (.dbf, .prj, ...) under the same stem, as the reader needs."""
    ext = member_extension(info.filename)
    limit = MAX_SPREADSHEET_BYTES if ext in SPREADSHEET_EXTENSIONS else MAX_FILE_BYTES
    if info.file_size > limit:
        raise TooLarge(f"member is larger than the {limit}-byte limit")
    folder = Path(tempfile.mkdtemp())
    raw = folder / f"member.{ext}"
    members = [(info, raw)]
    if ext == "shp":
        by_name = {i.filename.lower(): i for i in archive.infolist()}
        stem = info.filename[:-3].lower()
        members += [(by_name[stem + side], folder / f"member.{side}") for side in SHAPEFILE_SIDECARS
                    if stem + side in by_name]
    try:
        for member, path in members:
            with archive.open(member) as source:
                copy_capped(source, path, limit)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return raw


def parquet_summary(path: Path) -> dict[str, Any]:
    """Column names, row count and per-column min/max from a Parquet footer (no data read)."""
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(path)
    meta = pf.metadata
    stats: dict[str, list[Any]] = {}
    for g in range(meta.num_row_groups):
        group = meta.row_group(g)
        for j in range(group.num_columns):
            column = group.column(j)
            st = column.statistics
            if st is None or not st.has_min_max:
                continue
            name, current = column.path_in_schema, stats.get(column.path_in_schema)
            try:
                stats[name] = [min(current[0], st.min), max(current[1], st.max)] if current else [st.min, st.max]
            except TypeError:  # mixed or incomparable types
                continue
    return {"columns": parquet_columns(pf.schema_arrow.names), "rows": meta.num_rows, "stats": stats,
            "geo_bbox": geoparquet_bbox(pf.schema_arrow.metadata)}


def _columns_typed(output: dict[str, Any], semantic: str) -> list[str]:
    return [c["name"] for c in output.get("columns", []) if semantic in (c.get("semantic_types") or [])]


def _stats_bbox(stats: dict[str, list[Any]], output: dict[str, Any]) -> list[float] | None:
    """Bounding box from footer min/max of the columns the profiler typed lat/long."""
    for lat in _columns_typed(output, LATITUDE):
        for lon in _columns_typed(output, LONGITUDE):
            if lat in stats and lon in stats:
                try:
                    bbox = [float(stats[lon][0]), float(stats[lat][0]), float(stats[lon][1]), float(stats[lat][1])]
                except (TypeError, ValueError):
                    continue
                if _valid_bbox(bbox):
                    return bbox
    return None


def _stats_dates(stats: dict[str, list[Any]], output: dict[str, Any]) -> tuple[str | None, str | None]:
    """(start, end) from footer min/max of date/time columns, when stored as dates."""
    starts, ends = [], []
    for name in _columns_typed(output, DATETIME):
        lo, hi = stats.get(name, [None, None])
        if isinstance(lo, (dt.date, dt.datetime)) and isinstance(hi, (dt.date, dt.datetime)):
            starts.append(lo.isoformat()[:10])
            ends.append(hi.isoformat()[:10])
    return (min(starts), max(ends)) if starts else (None, None)


def _union_bbox(a: list[float] | None, b: list[float] | None) -> list[float] | None:
    if not a or not b:
        return a or b
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _union_range(a: tuple, b: tuple) -> tuple:
    starts = [v for v in (a[0], b[0]) if v]
    ends = [v for v in (a[1], b[1]) if v]
    return (min(starts) if starts else None, max(ends) if ends else None)


MAX_PARTITIONS_LISTED = 1000


def partition_summary(sampled: dict[str, dict[str, Any]], totals: dict[str, int]) -> list[dict[str, Any]]:
    """One entry per partition of a group: its parts, and the box and time range of
    the parts that were read."""
    out = []
    for label in sorted(totals)[:MAX_PARTITIONS_LISTED]:
        part = sampled.get(label) or {}
        out.append({"key": label, "parts": totals[label], "sampled_parts": part.get("sampled_parts", 0),
                    "rows_sampled": part.get("rows_sampled", 0), "bbox": part.get("bbox"),
                    "start": (part.get("time") or (None, None))[0], "end": (part.get("time") or (None, None))[1]})
    return out


def _part_tables(raw: Path, ext: str) -> list[Table]:
    """The tables of one group part: its user tables for a database, its datasets for a workbook
    with 2+ data sheets (each its own schema, like a database table), else the file itself."""
    if ext in SPREADSHEET_EXTENSIONS:
        sheets = workbook_sheets(raw, ext)
        if data_sheet_count(sheets) >= 2:
            docs, tables = workbook_docs(sheets, ""), []
            try:
                for entry in workbook_datasets(sheets):
                    tables.append(workbook_table(entry, sheets, docs))
            except Exception:
                for table in tables:
                    table.path.unlink(missing_ok=True)
                raise
            return tables
    if ext not in DATABASE_EXTENSIONS:
        return [normalize_table(raw, ext)]
    tables = []
    try:
        for name in database_tables(raw):
            read = read_database_table(raw, name)
            out = Path(tempfile.NamedTemporaryFile(delete=False, suffix=".csv").name)
            table = _write_table(read.header, read.rows, out)
            table.geo_bbox, table.geometry_type = read.bbox, read.geometry_type
            tables.append(table)
    except Exception:
        for table in tables:
            table.path.unlink(missing_ok=True)
        raise
    return tables


def profile_member_group(dataset_meta: dict[str, Any], opener=open_remote_zip) -> list[dict[str, Any]]:
    """Profile a table split into many zip members as one dataset (one record per schema).

    The first sampled part of each schema is profiled whole (types, semantics,
    coverage). Other sampled Parquet parts only have their footer read: row count
    and min/max of the lat/long and date columns, merged into the box and time
    range. The total row count is extrapolated from the sampled parts' share of
    the group's uncompressed bytes (nb_rows_estimated).
    """
    group = dataset_meta["member_group"]
    group_id = dataset_meta["dataset_id"]
    archives = {a["dataset_id"]: a for a in group["archives"]}
    samples_by_archive: dict[str, list[dict[str, Any]]] = {}
    for sample in group["samples"]:
        samples_by_archive.setdefault(sample["archive"], []).append(sample)

    schemas: dict[tuple, dict[str, Any]] = {}  # column names -> merged state

    def add_full(key, table, ext, archive, info):
        headers, rows, output, errors = profile_table(table)
        meta = {**dataset_meta, "file_key": f"{archive['file_key']}/{info.filename}", "file_extension": ext,
                "file_size": info.file_size}
        record = assemble_record(meta, table, headers, rows, output, errors)
        coverage = record["temporal_coverage"]
        bbox, time = record["profiler_metadata"]["spatial_bbox"], (coverage["start"], coverage["end"])
        if key not in schemas:
            schemas[key] = {"record": record, "output": output, "bbox": bbox, "time": time,
                            "rows": 0, "bytes": 0, "parts": 0, "profiled": 0, "partitions": {}}
        state = schemas[key]
        state["bbox"] = _union_bbox(state["bbox"], bbox)
        state["time"] = _union_range(state["time"], time)
        state["profiled"] += 1
        return bbox, time

    def add_part(state, sample, info, rows, part_bbox, part_time, nbytes=None):
        state["rows"] += rows
        state["bytes"] += info.file_size if nbytes is None else nbytes
        state["parts"] += 1
        label = sample.get("partition")
        if label is not None:
            part = state["partitions"].setdefault(label, {"sampled_parts": 0, "rows_sampled": 0,
                                                          "bbox": None, "time": (None, None)})
            part["sampled_parts"] += 1
            part["rows_sampled"] += rows
            part["bbox"] = _union_bbox(part["bbox"], part_bbox)
            part["time"] = _union_range(part["time"], part_time)

    for archive_id, samples in samples_by_archive.items():
        archive = archives[archive_id]
        try:
            with opener(archive["url"], archive["size"]) as zf:
                for sample in samples:
                    raw = table = None
                    part_bbox, part_time = None, (None, None)
                    try:
                        info = zf.getinfo(sample["member"])
                        ext = member_extension(info.filename)
                        raw = _extract_member(zf, info)
                        if ext == "parquet":
                            summary = parquet_summary(raw)
                            key = tuple(summary["columns"])
                            if key not in schemas:
                                table = normalize_table(raw, ext)
                                part_bbox, part_time = add_full(key, table, ext, archive, info)
                            state = schemas[key]
                            part_bbox = _union_bbox(part_bbox, _stats_bbox(summary["stats"], state["output"]))
                            part_bbox = _union_bbox(part_bbox, summary["geo_bbox"])
                            part_time = _union_range(part_time, _stats_dates(summary["stats"], state["output"]))
                            state["bbox"] = _union_bbox(state["bbox"], part_bbox)
                            state["time"] = _union_range(state["time"], part_time)
                            add_part(state, sample, info, summary["rows"], part_bbox, part_time)
                        else:
                            # A database part (GeoPackage, SQLite) holds tables, not rows: each table
                            # is a part of its own schema. Read as text it was one binary "column".
                            tables = _part_tables(raw, ext)
                            try:
                                all_rows = sum(t.rows for t in tables) or 1
                                for table in tables:
                                    part_bbox, part_time = None, (None, None)
                                    key = tuple(table.headers)
                                    if key not in schemas or schemas[key]["profiled"] < MAX_GROUP_FULL_PROFILES:
                                        part_bbox, part_time = add_full(key, table, ext, archive, info)
                                    state = schemas[key]
                                    # Layer formats know their extent without profiling (shapefile
                                    # header, database geometry blobs).
                                    if table.geometry_type:
                                        part_bbox = _union_bbox(part_bbox, table.geo_bbox)
                                        state["bbox"] = _union_bbox(state["bbox"], table.geo_bbox)
                                    # A file's bytes are split over its tables, so the row
                                    # extrapolation counts each file once.
                                    share = table.rows / all_rows if len(tables) > 1 else 1.0
                                    add_part(state, sample, info, table.rows, part_bbox, part_time,
                                             nbytes=info.file_size * share)
                            finally:
                                for t in tables:
                                    t.path.unlink(missing_ok=True)
                                table = None
                    except Exception as exc:
                        LOGGER.warning("Skipping group part %s: %r", sample["member"], exc)
                    finally:
                        if raw is not None:
                            shutil.rmtree(raw.parent, ignore_errors=True)
                        if table is not None:
                            table.path.unlink(missing_ok=True)
        except Exception as exc:  # the zip itself couldn't be opened
            LOGGER.warning("Skipping group archive %s: %r", archive["file_key"], exc)

    sampled_bytes = sum(state["bytes"] for state in schemas.values())
    records = []
    for i, (key, state) in enumerate(sorted(schemas.items(), key=lambda kv: -kv[1]["bytes"])):
        record = state["record"]
        doc_id = group_id if i == 0 else f"{group_id}:{hashlib.sha1('|'.join(key).encode()).hexdigest()[:8]}"
        scale = group["total_bytes"] / sampled_bytes if sampled_bytes else 1.0
        title = (dataset_meta.get("record") or {}).get("title", "")
        record.update({
            "id": doc_id,
            "title": f"{title}: {dataset_meta['file_key']}".strip(": "),
            "archive_dataset_id": group_id,
            "temporal_coverage": {"start": state["time"][0], "end": state["time"][1]},
        })
        pm = record["profiler_metadata"]
        pm.update({"nb_rows": int(round(state["rows"] * scale)), "nb_rows_estimated": scale != 1.0,
                   "spatial_bbox": state["bbox"]})
        record["source_record"].update({
            "file_key": dataset_meta["file_key"],
            "file_size": group["total_bytes"],
            "member_group": {"pattern": group["pattern"], "total_members": group["total_members"],
                             "archives": len(group["archives"]), "sampled_parts": state["parts"],
                             "profiled_parts": state["profiled"], "schemas": len(schemas),
                             "all_parts_read": bool(group.get("full_scan")),
                             # Which file holds which slice (city, region): Juliana's map
                             # from the distinguishing feature to the files.
                             "partitions": partition_summary(state["partitions"], group.get("partitions") or {})},
        })
        record.pop("spatial_coverage", None)
        if state["bbox"]:
            b = state["bbox"]
            record["spatial_coverage"] = {"label": "", "bbox": {
                "type": "envelope", "coordinates": [[b[0], b[3]], [b[2], b[1]]]}}
        records.append(record)
    return records


async def build_group_records(dataset_meta: dict[str, Any], **_unused) -> list[dict[str, Any]]:
    """Profile a grouped split table (see profile_member_group) off the event loop."""
    async with PROFILER_SLOTS:
        return await asyncio.to_thread(profile_member_group, dataset_meta)


async def build_archive_records(dataset_meta: dict[str, Any], max_sample_rows: int | None = None,
                                max_sample_bytes: int | None = None,
                                http_timeout_seconds: float = 30.0) -> list[dict[str, Any]]:
    """Download a small zip (up to SMALL_ARCHIVE_BYTES) and profile its tabular members."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    path = Path(tmp.name)
    try:
        with tmp:
            async with async_client(max(http_timeout_seconds, 120.0)) as client:
                async with client.stream("GET", dataset_meta["file_url"], headers={"Accept": "*/*"}) as response:
                    response.raise_for_status()
                    downloaded = 0
                    async for chunk in response.aiter_bytes():
                        downloaded += len(chunk)
                        if downloaded > SMALL_ARCHIVE_BYTES:
                            raise TooLarge(f"archive is larger than the {SMALL_ARCHIVE_BYTES}-byte download limit")
                        tmp.write(chunk)
        async with PROFILER_SLOTS:
            return await asyncio.to_thread(profile_archive, path, dataset_meta)
    finally:
        path.unlink(missing_ok=True)


def profile_local_file(path: Path, dataset_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the whole transformer on a local file, without network (tests, benchmarks)."""
    path = Path(path)
    extension = member_extension(path.name)
    meta = {"dataset_id": f"local:{path.name}", "file_key": path.name, **(dataset_meta or {})}
    table = load_local_table(path, extension)
    try:
        headers, rows, profiler_output, errors = profile_table(table)
        return assemble_record(meta, table, headers, rows, profiler_output, errors)
    finally:
        table.path.unlink(missing_ok=True)


async def main() -> None:
    """Usage: python -m crawlers.invenio.transformer <domain> [record_id]"""
    from crawlers.invenio.crawler import discover_invenio_datasets

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    domain = sys.argv[1] if len(sys.argv) > 1 else "ultraviolet.library.nyu.edu"
    query = f"id:{sys.argv[2]}" if len(sys.argv) > 2 else ""
    entries = await discover_invenio_datasets(domain, limit=1, query=query)
    if not entries:
        raise SystemExit("no tabular files found")
    result = await build_invenio_record(entries[0])
    result.pop("sample", None)
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str)[:4000])


if __name__ == "__main__":
    asyncio.run(main())
