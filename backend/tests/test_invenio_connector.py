"""Offline reliability tests for the InvenioRDM connector.

Covers discovery parsing (crawler) and the full transformer on local fixture files,
including every failure mode found on UltraViolet, Zenodo and CaltechDATA so far.
No network, no Docker services. Run before merging any connector change:

    cd backend && python -m unittest tests.test_invenio_connector -v

Takes ~1-2 minutes: each transformer test runs atlas-profiler for real.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from crawlers.coverage import admin_bbox, bbox_from_profiler, geo_data, temporal_from_profiler, temporal_from_year_columns
import zipfile

from crawlers.invenio.archives import member_dataset_id, select_archive_members
from crawlers.invenio.crawler import archive_member_entries, file_entries, html_to_text, summarize_record
from crawlers.socrata.transformer import _safe_datetime
from crawlers.invenio.transformer import MAX_PROFILED_COLUMNS, profile_archive, profile_local_file

DOMAIN = "repo.example.edu"


def invenio_record(files: dict[str, int], access: str = "public") -> dict:
    """A minimal record in the standard InvenioRDM JSON shape."""
    return {
        "id": "abcde-12345",
        "updated": "2026-01-02T03:04:05+00:00",
        "pids": {"doi": {"identifier": "10.1234/abcde-12345"}},
        "access": {"files": access},
        "metadata": {
            "title": "Test record",
            "description": "<p>Line one &amp; <b>two</b></p>",
            "resource_type": {"id": "dataset"},
            "creators": [{"person_or_org": {"name": "Doe, Jane"}}],
            "subjects": [{"subject": "Testing"}],
            "rights": [{"id": "cc-by-4.0"}],
            "publication_date": "2026-01",
        },
        "files": {"entries": {key: {"id": f"id-{i}", "key": key, "size": size}
                              for i, (key, size) in enumerate(files.items())}},
    }


class DiscoveryTests(unittest.TestCase):
    def test_keeps_only_public_tabular_files_under_the_size_cap(self):
        record = invenio_record({"a.csv": 10, "b.XLSX": 10, "c.pdf": 10, "README.md": 10, "huge.csv": 10**9,
                                 "d.csv.gz": 10, "e.parquet": 10, "f.fastq.gz": 10})
        entries = file_entries(record, DOMAIN, max_file_bytes=10**6)
        self.assertEqual([e["file_key"] for e in entries], ["a.csv", "b.XLSX", "d.csv.gz", "e.parquet"])
        self.assertEqual([e["file_extension"] for e in entries], ["csv", "xlsx", "csv.gz", "parquet"])

    def test_restricted_records_yield_nothing(self):
        record = invenio_record({"a.csv": 10}, access="restricted")
        self.assertEqual(file_entries(record, DOMAIN, max_file_bytes=10**6), [])

    def test_ids_are_domain_scoped_and_urls_are_quoted(self):
        entry = file_entries(invenio_record({"my data.csv": 10}), DOMAIN, max_file_bytes=10**6)[0]
        self.assertEqual(entry["dataset_id"], f"{DOMAIN}:abcde-12345:id-0")
        self.assertTrue(entry["file_url"].endswith("/files/my%20data.csv/content"))
        self.assertEqual(entry["source_updated_at"], "2026-01-02T03:04:05+00:00")

    def test_record_metadata_is_carried_and_html_stripped(self):
        summary = summarize_record(invenio_record({}), DOMAIN)
        self.assertEqual(summary["description"], "Line one & two")
        self.assertEqual(summary["doi"], "10.1234/abcde-12345")
        self.assertEqual(summary["creators"], ["Doe, Jane"])
        self.assertEqual(summary["landing_url"], f"https://{DOMAIN}/records/abcde-12345")
        self.assertEqual(html_to_text(None), "")


class ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.zip_path = Path(cls.tmp.name) / "data.zip"
        frame = pd.DataFrame({"year": range(2000, 2020), "value": range(20), "label": ["a", "b"] * 10})
        sheet = Path(cls.tmp.name) / "sheet.xlsx"
        frame.to_excel(sheet, index=False)
        with zipfile.ZipFile(cls.zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("data/b_table.csv", frame.to_csv(index=False))
            archive.writestr("data/a_table.tsv", frame.to_csv(index=False, sep="\t"))
            archive.write(sheet, "data/sheet.xlsx")
            archive.writestr("__MACOSX/data/._b_table.csv", "resource fork")
            archive.writestr("data/.hidden.csv", "x,y\n1,2\n")
            archive.writestr("data/~$lock.xlsx", "lock")
            archive.writestr("data/readme.txt", "not tabular")
            archive.writestr("data/empty_dir/", "")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_member_selection_skips_junk_and_caps(self):
        with zipfile.ZipFile(self.zip_path) as archive:
            members, total = select_archive_members(archive)
            self.assertEqual([m.filename for m in members], ["data/a_table.tsv", "data/b_table.csv", "data/sheet.xlsx"])
            self.assertEqual(total, 3)
            capped, total = select_archive_members(archive, limit=2)
            self.assertEqual((len(capped), total), (2, 3))

    def test_small_archive_profiles_each_member(self):
        meta = {"dataset_id": f"{DOMAIN}:abcde-12345:zip-id", "file_key": "data.zip"}
        records = profile_archive(self.zip_path, meta)
        self.assertEqual(len(records), 3)
        for record in records:
            self.assertEqual(record["errors"], [])
            self.assertEqual([c["name"] for c in record["profiler_metadata"]["columns"]], ["year", "value", "label"])
            self.assertEqual(record["archive_dataset_id"], meta["dataset_id"])
            self.assertEqual(record["source_record"]["archive"]["tabular_members"], 3)
        self.assertEqual(records[1]["id"], member_dataset_id(meta["dataset_id"], "data/b_table.csv"))
        self.assertEqual(records[1]["temporal_coverage"], {"start": "2000-01-01", "end": "2019-12-31"})

    def test_large_archive_becomes_one_job_per_member(self):
        entry = {"dataset_id": f"{DOMAIN}:abcde-12345:zip-id", "file_key": "data.zip", "file_extension": "zip",
                 "file_size": 10**10, "file_url": "https://repo.example.edu/files/data.zip/content", "record": {}}
        with zipfile.ZipFile(self.zip_path) as archive:
            jobs = archive_member_entries(entry, archive)
        self.assertEqual([j["zip_member"] for j in jobs], ["data/a_table.tsv", "data/b_table.csv", "data/sheet.xlsx"])
        self.assertEqual([j["file_extension"] for j in jobs], ["tsv", "csv", "xlsx"])
        # Crawler and transformer must derive the same id for a member.
        self.assertEqual(jobs[1]["dataset_id"], member_dataset_id(entry["dataset_id"], "data/b_table.csv"))
        self.assertEqual(jobs[0]["archive"]["url"], entry["file_url"])

    def test_parquet_and_gz_members(self):
        frame = pd.DataFrame({"year": range(2000, 2020), "value": range(20)})
        path = Path(self.tmp.name) / "mixed.zip"
        import gzip, io
        parquet, gz = io.BytesIO(), io.BytesIO()
        frame.to_parquet(parquet, index=False)
        with gzip.GzipFile(fileobj=gz, mode="wb") as fh:
            fh.write(frame.to_csv(index=False).encode())
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("tiles/part-0.parquet", parquet.getvalue())
            archive.writestr("tables/table.csv.gz", gz.getvalue())
            archive.writestr("notes/other.txt.gz", b"not tabular")
        records = profile_archive(path, {"dataset_id": f"{DOMAIN}:r:z", "file_key": "mixed.zip"})
        self.assertEqual(sorted(r["source_record"]["archive"]["member"] for r in records),
                         ["tables/table.csv.gz", "tiles/part-0.parquet"])
        for record in records:
            self.assertEqual(record["profiler_metadata"]["nb_rows"], 20)
            self.assertEqual(record["temporal_coverage"], {"start": "2000-01-01", "end": "2019-12-31"})

    def run_discovery(self, record, fake_expand, **kwargs):
        import asyncio
        from unittest import mock
        import crawlers.invenio.crawler as crawler

        page = {"hits": {"hits": [record]}, "links": {}}

        class FakeResponse:
            status_code = 200
            def raise_for_status(self): pass
            def json(self): return page

        class FakeClient:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass
            async def get(self, *a, **k): return FakeResponse()

        report = {}
        with mock.patch.object(crawler, "expand_archive", fake_expand), \
             mock.patch.object(crawler, "async_client", lambda *a, **k: FakeClient()):
            jobs = asyncio.run(crawler.discover_invenio_datasets(DOMAIN, report=report, **kwargs))
        return jobs, report

    def test_record_discovery_groups_tiles_and_caps_single_tables(self):
        letters = "abcdefghijklmnopqrstuvwxyz"
        record = invenio_record({f"city_{i}.zip": 10**9 for i in range(5)})

        def fake_expand(entry, unlisted=None, image_sets=None):  # each zip: 30 tiles of one table + 20 distinct tables
            i = int(entry["file_key"].split("_")[1].split(".")[0])
            archive = {"dataset_id": entry["dataset_id"], "file_key": entry["file_key"], "url": entry["file_url"],
                       "size": entry["file_size"], "tabular_members": 50}
            names = [f"city{i}/part.{j}.parquet" for j in range(30)] + [f"{letters[i]}{letters[j]}.csv" for j in range(20)]
            return [{**entry, "dataset_id": f"{entry['dataset_id']}:{n}", "file_key": f"{entry['file_key']}/{n}",
                     "file_extension": n.rsplit(".", 1)[1], "file_size": 1000, "zip_member": n, "archive": archive}
                    for n in names]

        from unittest import mock
        import crawlers.invenio.crawler as crawler
        jobs, report = self.run_discovery(record, fake_expand, limit=1000)
        group = [j for j in jobs if j.get("member_group")][0]["member_group"]
        self.assertEqual(len(group["samples"]), 150)  # small group: every part is read
        self.assertTrue(group["full_scan"])
        self.assertEqual(group["partitions"], {f"city_{i}": 30 for i in range(5)})  # one zip per city
        with mock.patch.object(crawler, "FULL_SCAN_MEMBERS", 100):
            jobs, report = self.run_discovery(record, fake_expand, limit=1000)
        groups = [j for j in jobs if j.get("member_group")]
        self.assertEqual(len(groups), 1)  # 150 tiles over 5 zips -> one dataset
        group = groups[0]["member_group"]
        self.assertEqual((group["pattern"], group["total_members"], len(group["archives"])), ("part.#.parquet", 150, 5))
        self.assertEqual(len(group["samples"]), 40)
        self.assertEqual(len({s["archive"] for s in group["samples"]}), 5)  # every zip sampled
        self.assertEqual(len(jobs) - 1, 50)  # single tables: capped per record
        self.assertTrue(report["complete"])
        _, report = self.run_discovery(record, fake_expand, limit=10)
        self.assertFalse(report["complete"])  # cut by limit: never prune on this

    def test_small_zips_are_not_capped_per_record(self):  # UAE Open Data: 60 small zips of distinct tables
        record = invenio_record({f"table_{i}.zip": 1000 for i in range(60)})

        def fake_expand(entry, unlisted=None, image_sets=None):
            return [{**entry, "archive_tabular_members": 3}]

        jobs, _ = self.run_discovery(record, fake_expand, limit=1000)
        self.assertEqual(len(jobs), 60)

    def test_same_table_in_two_formats_is_profiled_once(self):
        path = Path(self.tmp.name) / "formats.zip"
        frame = pd.DataFrame({"a": [1, 2]})
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("t/Social.csv", frame.to_csv(index=False))
            archive.writestr("t/Social.xls", b"old excel")
            archive.writestr("t/Other.xlsx", b"excel")
        with zipfile.ZipFile(path) as archive:
            members, total = select_archive_members(archive)
        self.assertEqual([m.filename for m in members], ["t/Other.xlsx", "t/Social.csv"])

    def make_tile_zips(self, cities):
        """One zip per city, each holding Parquet tiles with lat/lon and dates."""
        from crawlers.invenio.crawler import archive_member_entries
        members = []
        for i, (name, lon) in enumerate(cities):
            path = Path(self.tmp.name) / f"{name}.zip"
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                for j in range(6):
                    frame = pd.DataFrame({
                        "latitude": np.linspace(30 + j, 30.5 + j, 50), "longitude": np.linspace(lon, lon + 0.5, 50),
                        "observed": pd.date_range(f"{2000 + i}-01-01", periods=50, freq="D"),
                        "landuse": ["urban", "water"] * 25})
                    buf = io.BytesIO()
                    frame.to_parquet(buf, index=False)
                    archive.writestr(f"{name}/parts/part.{j}.parquet", buf.getvalue())
            entry = {"dataset_id": f"{DOMAIN}:tiles-rec:{name}", "file_key": f"{name}.zip", "file_extension": "zip",
                     "file_size": path.stat().st_size, "file_url": str(path),
                     "record": {"title": "Land use", "record_id": "tiles-rec"}}
            with zipfile.ZipFile(path) as archive:
                members += archive_member_entries(entry, archive)
        return members

    def test_group_profile_covers_every_zip(self):
        from crawlers.invenio.crawler import group_job
        from crawlers.invenio.transformer import profile_member_group
        members = self.make_tile_zips([("houston", -95.5), ("boston", -71.2), ("denver", -105.0)])
        job = group_job("part.#.parquet", members)
        records = profile_member_group(job, opener=lambda url, size: zipfile.ZipFile(url))
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["id"], job["dataset_id"])
        self.assertEqual(record["archive_dataset_id"], job["dataset_id"])
        bbox = record["profiler_metadata"]["spatial_bbox"]
        self.assertAlmostEqual(bbox[0], -105.0)  # west edge from Denver
        self.assertAlmostEqual(bbox[2], -70.7)   # east edge from Boston
        self.assertEqual(record["temporal_coverage"]["start"], "2000-01-01")
        self.assertEqual(record["temporal_coverage"]["end"], "2002-02-19")
        self.assertEqual(record["profiler_metadata"]["nb_rows"], 18 * 50)  # all parts sampled: exact
        self.assertFalse(record["profiler_metadata"]["nb_rows_estimated"])
        self.assertEqual(record["source_record"]["member_group"]["total_members"], 18)
        # Which zip holds which city, with each city's own box and time range.
        partitions = {p["key"]: p for p in record["source_record"]["member_group"]["partitions"]}
        self.assertEqual(sorted(partitions), ["boston", "denver", "houston"])
        self.assertEqual(partitions["denver"]["parts"], 6)
        self.assertEqual(partitions["denver"]["rows_sampled"], 300)
        self.assertAlmostEqual(partitions["denver"]["bbox"][0], -105.0)
        self.assertAlmostEqual(partitions["boston"]["bbox"][2], -70.7)
        self.assertEqual(partitions["houston"]["start"], "2000-01-01")

    def test_partitions_by_folder_in_one_zip(self):  # uMORPH: oceania/R066_C162.parquet
        from crawlers.invenio.crawler import partition_labels
        archive = {"file_key": "tiles.zip"}
        members = [{"zip_member": n, "archive": archive} for n in
                   ("data/oceania/r1.parquet", "data/oceania/r2.parquet", "data/europe/r1.parquet")]
        self.assertEqual(partition_labels(members), ["oceania", "oceania", "europe"])
        flat = [{"zip_member": f"parts/part.{i}.parquet", "archive": archive} for i in range(3)]
        self.assertEqual(partition_labels(flat), [None, None, None])

    def test_every_part_read_splits_rare_schemas(self):
        """A part with other columns is its own dataset even when sampling would miss it."""
        from crawlers.invenio.crawler import archive_member_entries, group_job
        from crawlers.invenio.transformer import profile_member_group
        path = Path(self.tmp.name) / "tables.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for j in range(12):  # Table1..Table12: one has different columns
                frame = pd.DataFrame({"region": ["a", "b"], "value": [1, 2]}) if j != 5 else \
                    pd.DataFrame({"school": ["x", "y"], "enrolled": [10, 20], "year": [2020, 2021]})
                archive.writestr(f"Table{j + 1}.csv", frame.to_csv(index=False))
        entry = {"dataset_id": f"{DOMAIN}:t-rec:tables", "file_key": "tables.zip", "file_extension": "zip",
                 "file_size": path.stat().st_size, "file_url": str(path), "record": {"title": "Tables"}}
        with zipfile.ZipFile(path) as archive:
            members = archive_member_entries(entry, archive)
        sampled = group_job("table#.csv", members, max_samples=4, full_scan_members=0)
        self.assertNotIn("Table6.csv", {s["member"] for s in sampled["member_group"]["samples"]})
        records = profile_member_group(group_job("table#.csv", members), opener=lambda url, size: zipfile.ZipFile(url))
        self.assertEqual(len(records), 2)
        self.assertEqual(sorted(r["source_record"]["member_group"]["sampled_parts"] for r in records), [1, 11])
        self.assertTrue(all(r["source_record"]["member_group"]["all_parts_read"] for r in records))

    def test_group_of_geopackages_reads_their_tables(self):
        """Per-city GeoPackages grouped by name were read as CSV: one "column" of SQLite header bytes."""
        import sqlite3

        from crawlers.invenio.crawler import archive_member_entries, group_job
        from crawlers.invenio.transformer import profile_member_group
        path = Path(self.tmp.name) / "cities.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for i, city in enumerate(["accra", "lagos", "nairobi", "kampala"]):
                db = Path(self.tmp.name) / f"{city}.gpkg"
                con = sqlite3.connect(db)
                con.execute("create table plots (city text, plot_area real, min_size real)")
                con.executemany("insert into plots values (?, ?, ?)", [(city, 100.0 + j, 50.0) for j in range(10 + i)])
                if city == "lagos":  # a second table in one file: its own schema
                    con.execute("create table notes (note text)")
                    con.execute("insert into notes values ('surveyed 2019')")
                con.commit()
                con.close()
                archive.write(db, f"{city}/city_name_large_{city}.gpkg")
        entry = {"dataset_id": f"{DOMAIN}:gp-rec:cities", "file_key": "cities.zip", "file_extension": "zip",
                 "file_size": path.stat().st_size, "file_url": str(path), "record": {"title": "Plot sizes"}}
        with zipfile.ZipFile(path) as archive:
            members = archive_member_entries(entry, archive)
        records = profile_member_group(group_job("city_name_large_#.gpkg", members),
                                       opener=lambda url, size: zipfile.ZipFile(url))
        self.assertEqual(len(records), 2)
        plots = max(records, key=lambda r: r["profiler_metadata"]["nb_rows"])
        self.assertEqual([c["name"] for c in plots["profiler_metadata"]["columns"]], ["city", "plot_area", "min_size"])
        self.assertEqual(plots["profiler_metadata"]["nb_rows"], 10 + 11 + 12 + 13)  # every city
        self.assertEqual(plots["source_record"]["member_group"]["sampled_parts"], 4)

    def test_binary_files_are_not_parsed_as_text(self):
        from crawlers.invenio.transformer import NotTabular, Unprofilable, normalize_table
        binary = Path(self.tmp.name) / "upload.csv"
        binary.write_bytes(b"SQLite format 3\x00\x10\x00\x01\x01\x00@  " + bytes(range(256)) * 50)
        with self.assertRaises(NotTabular):
            normalize_table(binary, "csv")
        with self.assertRaises(NotTabular):  # a database is read table by table, never as text
            normalize_table(binary, "gpkg")
        self.assertTrue(issubclass(NotTabular, Unprofilable))  # final: indexed as metadata, not retried

    def test_title_rows_above_the_header_are_skipped(self):
        from crawlers.invenio.transformer import normalize_table
        cases = {
            "preamble.csv": "Survey of things, 2015-2016\nSource: synthetic\n\nid,name,score\n1,a,3\n2,b,4\n",
            # Mexico census catalogs: a title in the first cell, the rest of the line empty
            "catalog.csv": "Municipios de la Cartografia,,,\n,,,\nclave,municipio,entidad,poblacion\n001,Aguascalientes,01,10\n",
        }
        expected = {"preamble.csv": (["id", "name", "score"], 2), "catalog.csv": (["clave", "municipio", "entidad", "poblacion"], 1)}
        for name, text in cases.items():
            path = Path(self.tmp.name) / name
            path.write_text(text)
            table = normalize_table(path, "csv")
            self.assertEqual((table.headers, table.rows), expected[name], name)

    def test_spreadsheet_caption_row_is_skipped(self):  # CaltechDATA supplemental tables
        from crawlers.invenio.transformer import normalize_table
        path = Path(self.tmp.name) / "supp.xlsx"
        rows = [["Table S1: binding affinities", None, None], [None, None, None],
                ["protein", "kd_nm", "replicates"], ["A", 1.5, 3], ["B", 2.0, 3]]
        pd.DataFrame(rows).to_excel(path, index=False, header=False)
        table = normalize_table(path, "xlsx")
        self.assertEqual(table.headers, ["protein", "kd_nm", "replicates"])
        self.assertEqual(table.rows, 2)

    def test_header_detection_leaves_normal_files_alone(self):
        from crawlers.invenio.transformer import header_row, normalize_table
        self.assertEqual(header_row([["a", "b", "c"], ["1", "", ""], ["2", "3", "4"]]), 0)  # sparse data row later
        self.assertEqual(header_row([["2001", "2002", "2003"], ["5", "6", "7"]]), 0)  # numeric header kept
        self.assertEqual(header_row([["only"], ["one"], ["column"]]), 0)  # one-column files
        path = Path(self.tmp.name) / "names.csv"
        path.write_text("city\xa0,score\nParis,1\n")
        self.assertEqual(normalize_table(path, "csv").headers, ["city", "score"])  # non-breaking space

    def test_units_row_becomes_column_metadata(self):  # names over units: units are never data
        from crawlers.invenio.transformer import normalize_table, profile_local_file
        path = Path(self.tmp.name) / "spectrum.csv"
        path.write_text("Wavelength,CO,N2\nnm,-,%\n250.1,0.1,3\n251.2,0.2,4\n252.3,0.3,5\n")
        table = normalize_table(path, "csv", path.name)
        self.assertEqual((table.headers, table.rows), (["Wavelength", "CO", "N2"], 3))
        self.assertEqual(table.units, {"Wavelength": "nm", "N2": "%"})  # a bare "-" isn't a unit
        columns = {c["name"]: c for c in profile_local_file(path)["profiler_metadata"]["columns"]}
        self.assertEqual(columns["Wavelength"].get("unit"), "nm")

    def test_side_by_side_tables_keep_the_main_one(self):  # a summary block right of the data
        from crawlers.invenio.transformer import normalize_table
        path = Path(self.tmp.name) / "sides.csv"
        lines = ["site,depth,count,,stat,value"] + [f"s{i},{i * 1.5},{i},,{'mean' if i == 1 else 'sd' if i == 2 else ''},"
                                                     f"{'4.5' if i < 3 else ''}" for i in range(1, 11)]
        path.write_text("\n".join(lines) + "\n")
        table = normalize_table(path, "csv", path.name)
        self.assertEqual((table.headers, table.rows), (["site", "depth", "count"], 10))
        self.assertEqual(table.region["small_tables_skipped"], 1)  # the 2 x 2 box: counted, not profiled
        lists = Path(self.tmp.name) / "subjects.csv"  # independent lists side by side, 2 empty columns apart
        lists.write_text("Category,,,Primary subject\n" + "".join(f"Art {i},,,Topic {i}\n" for i in range(6)))
        self.assertEqual(normalize_table(lists, "csv", lists.name).headers, ["Category", "Primary subject"])

    def test_same_schema_panels_are_one_table(self):  # figure panels: titles over repeated column names
        from crawlers.invenio.transformer import normalize_table
        path = Path(self.tmp.name) / "panels.xlsx"
        rows = [["Panel A", None, None, "Panel B", None], ["Time (s)", "Radius", None, "Time (s)", "Radius"]]
        rows += [[i, 7 - i / 10, None, i, 6 - i / 10] for i in range(5)] + [[5, 6.5, None, None, None]]
        pd.DataFrame(rows).to_excel(path, index=False, header=False)
        table = normalize_table(path, "xlsx", path.name)
        self.assertEqual(table.headers, ["Time (s)", "Radius"])
        self.assertEqual(table.rows, 6 + 5)  # both panels, one after the other
        self.assertEqual(table.region["parts"], 2)
        self.assertIn("Panel A", table.region["caption"])

    def test_codebook_first_workbook_profiles_the_data_sheet(self):  # 9 CaltechDATA workbooks
        from crawlers.invenio.transformer import profile_workbook_file
        path = Path(self.tmp.name) / "plates.xlsx"
        with pd.ExcelWriter(path) as writer:
            pd.DataFrame([["Variable", "Code", "Label"], ["status", "1", "alive"], ["", "2", "dead"]]).to_excel(
                writer, sheet_name="Codebook", index=False, header=False)
            pd.DataFrame({"plate": range(1, 9), "count": [3, 4, 5, 3, 2, 6, 7, 1],
                          "status": [1, 2, 1, 1, 2, 1, 2, 1]}).to_excel(writer, sheet_name="Data", index=False)
        records = profile_workbook_file(path, "xlsx", {"dataset_id": "wb:1", "file_key": path.name})
        self.assertEqual(len(records), 1)  # one data sheet: the normal single-table path
        self.assertEqual(records[0]["id"], "wb:1")
        self.assertEqual([c["name"] for c in records[0]["profiler_metadata"]["columns"]], ["plate", "count", "status"])
        self.assertEqual(records[0]["source_record"]["regions"]["sheet"], "Data")
        status = records[0]["profiler_metadata"]["columns"][2]  # the codebook sheet is its documentation
        self.assertEqual(status.get("value_labels_source"), "plates.xlsx#Codebook.csv")

    def test_multi_sheet_workbook_is_one_job_with_a_record_per_dataset(self):
        from crawlers.invenio.transformer import is_workbook_job, profile_workbook_file
        path = Path(self.tmp.name) / "figures.xlsx"
        with pd.ExcelWriter(path) as writer:
            for sheet in ("Figure 2b", "Figure 2c"):  # same columns: one dataset with two parts
                pd.DataFrame({"time": range(6), "signal": [0.1 * i for i in range(6)]}).to_excel(
                    writer, sheet_name=sheet, index=False)
            pd.DataFrame({"strain": ["N2", "csr-1", "WT", "SIN"], "lifespan": [18.4, 14.4, 20.0, 13.4],
                          "n": [47, 46, 72, 70]}).to_excel(writer, sheet_name="Table 1", index=False)
            pd.DataFrame([["Notes"], ["Figure 2: signal over time, arbitrary units."]]).to_excel(
                writer, sheet_name="Notes", index=False, header=False)
        meta = {"dataset_id": "wb:2", "file_key": path.name, "file_extension": "xlsx", "file_url": "https://x"}
        self.assertTrue(is_workbook_job(meta))
        self.assertTrue(is_workbook_job({**meta, "zip_member": "a/b.xlsx"}))  # a large zip's member too
        self.assertFalse(is_workbook_job({**meta, "member_group": {"pattern": "b#.xlsx"}}))  # groups: their own job
        records = profile_workbook_file(path, "xlsx", meta)
        by_key = {r["source_record"]["file_key"]: r for r in records}
        self.assertEqual(sorted(by_key), ["figures.xlsx#Figure 2b ... Figure 2c", "figures.xlsx#Table 1"])
        figures = by_key["figures.xlsx#Figure 2b ... Figure 2c"]
        self.assertEqual(figures["profiler_metadata"]["nb_rows"], 12)
        self.assertEqual(figures["source_record"]["workbook"]["sheets"], ["Figure 2b", "Figure 2c"])
        self.assertTrue(all(r["archive_dataset_id"] == "wb:2" and r["id"].startswith("wb:2:") for r in records))
        self.assertEqual(len({r["id"] for r in records}), 2)
        again = profile_workbook_file(path, "xlsx", meta)  # ids are stable across runs
        self.assertEqual(sorted(r["id"] for r in again), sorted(r["id"] for r in records))

    def write_figures_workbook(self, path):  # 2 data sheets with the same columns + a table + notes
        with pd.ExcelWriter(path) as writer:
            for sheet in ("Figure 2b", "Figure 2c"):
                pd.DataFrame({"time": range(6), "signal": [0.1 * i for i in range(6)]}).to_excel(
                    writer, sheet_name=sheet, index=False)
            pd.DataFrame({"strain": ["N2", "csr-1", "WT", "SIN"], "lifespan": [18.4, 14.4, 20.0, 13.4],
                          "n": [47, 46, 72, 70]}).to_excel(writer, sheet_name="Table 1", index=False)
            pd.DataFrame([["Notes"], ["Figure 2: signal over time, arbitrary units."]]).to_excel(
                writer, sheet_name="Notes", index=False, header=False)

    def test_workbook_in_a_small_zip_gets_every_data_sheet(self):  # read like a loose workbook
        import io
        from crawlers.invenio.transformer import profile_archive
        book, single = io.BytesIO(), io.BytesIO()
        self.write_figures_workbook(book)
        pd.DataFrame({"site": ["a", "b", "c"], "depth": [1.5, 2.0, 2.5]}).to_excel(single, index=False)
        path = Path(self.tmp.name) / "figs.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("data/figures.xlsx", book.getvalue())
            archive.writestr("data/sites.xlsx", single.getvalue())
        records = profile_archive(path, {"dataset_id": f"{DOMAIN}:r:figs", "file_key": "figs.zip"})
        by_key = {r["source_record"]["file_key"]: r for r in records}
        self.assertEqual(sorted(by_key), ["figs.zip/data/figures.xlsx#Figure 2b ... Figure 2c",
                                          "figs.zip/data/figures.xlsx#Table 1", "figs.zip/data/sites.xlsx"])
        self.assertEqual(by_key["figs.zip/data/figures.xlsx#Figure 2b ... Figure 2c"]["profiler_metadata"]["nb_rows"], 12)
        self.assertEqual(by_key["figs.zip/data/sites.xlsx"]["id"], member_dataset_id(f"{DOMAIN}:r:figs", "data/sites.xlsx"))
        for record in records:  # all hang off the zip, so a re-run removes datasets that disappeared
            self.assertEqual(record["archive_dataset_id"], f"{DOMAIN}:r:figs")
            self.assertEqual(record["source_record"]["archive"]["file_key"], "figs.zip")

    def test_workbook_member_of_a_large_zip_gets_every_data_sheet(self):
        import asyncio
        import io
        from unittest import mock
        import crawlers.invenio.transformer as transformer
        book = io.BytesIO()
        self.write_figures_workbook(book)
        path = Path(self.tmp.name) / "big.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("data/figures.xlsx", book.getvalue())
        archive_id = f"{DOMAIN}:r:big"
        job = {"dataset_id": member_dataset_id(archive_id, "data/figures.xlsx"), "file_key": "big.zip/data/figures.xlsx",
               "file_extension": "xlsx", "file_url": "https://x/big.zip", "zip_member": "data/figures.xlsx",
               "archive": {"dataset_id": archive_id, "file_key": "big.zip", "url": str(path),
                           "size": path.stat().st_size, "tabular_members": 1}}
        self.assertTrue(transformer.is_workbook_job(job))
        with mock.patch.object(transformer, "open_remote_zip", lambda url, size: zipfile.ZipFile(url)):
            records = asyncio.run(transformer.build_workbook_records(job))
        self.assertEqual(sorted(r["source_record"]["file_key"] for r in records),
                         ["big.zip/data/figures.xlsx#Figure 2b ... Figure 2c", "big.zip/data/figures.xlsx#Table 1"])
        for record in records:  # linked to the member job (its re-run removes what disappeared)
            self.assertEqual(record["archive_dataset_id"], job["dataset_id"])
            self.assertTrue(record["id"].startswith(job["dataset_id"] + ":"))
            self.assertEqual(record["source_record"]["archive"]["member"], "data/figures.xlsx")
        with mock.patch.object(transformer, "MAX_SPREADSHEET_BYTES", 10), \
                mock.patch.object(transformer, "open_remote_zip", lambda url, size: zipfile.ZipFile(url)):
            [blank] = asyncio.run(transformer.build_workbook_records(job))  # over the cap: final, says why
        self.assertEqual(blank["id"], job["dataset_id"])
        self.assertTrue(blank["errors"][0].startswith("not profiled: member is larger"))

    def test_one_sheet_per_year_is_one_dataset(self):  # UAE Open Data: sheets 01, 02 with 01_MOT_M, 02_MOT_M
        from crawlers.invenio.transformer import profile_workbook_file
        path = Path(self.tmp.name) / "causes.xlsx"
        emirates = ["Abu Dhabi", "Dubai", "Sharjah", "Ajman"]
        with pd.ExcelWriter(path) as writer:
            for year in ("01", "02"):
                pd.DataFrame({"emirate_en": emirates, "ID": range(1, 5), f"{year}_MOT_M": [10, 20, 30, 40],
                              f"{year}_MOT_F": [1, 2, 3, 4]}).to_excel(writer, sheet_name=year, index=False)
            # same columns in another order: one dataset, columns lined up by name
            pd.DataFrame({"year": [2001, 2002], "value": [5, 6], "emirate": ["Dubai", "Ajman"]}).to_excel(
                writer, sheet_name="original01-03", index=False)
            pd.DataFrame({"year": [2005, 2007], "emirate": ["Sharjah", "Dubai"], "value": [7, 8]}).to_excel(
                writer, sheet_name="original0507", index=False)
            # numbered columns within one sheet are real columns, not a period
            pd.DataFrame({"emirate_en": emirates, "05_value": [1, 2, 3, 4], "06_value": [5, 6, 7, 8]}).to_excel(
                writer, sheet_name="edited", index=False)
        records = profile_workbook_file(path, "xlsx", {"dataset_id": "wb:y", "file_key": path.name})
        by_key = {r["source_record"]["file_key"]: r for r in records}
        self.assertEqual(sorted(by_key), ["causes.xlsx#01 ... 02", "causes.xlsx#edited",
                                          "causes.xlsx#original01-03 ... original0507"])
        years = by_key["causes.xlsx#01 ... 02"]["profiler_metadata"]
        self.assertEqual([c["name"] for c in years["columns"]], ["emirate_en", "ID", "MOT_M", "MOT_F", "sheet"])
        self.assertEqual(years["nb_rows"], 8)
        original = by_key["causes.xlsx#original01-03 ... original0507"]["profiler_metadata"]
        self.assertEqual([c["name"] for c in original["columns"]], ["year", "value", "emirate"])
        value = next(c for c in original["columns"] if c["name"] == "value")
        self.assertEqual(value["structural_type"], "http://schema.org/Integer")  # 7, 8 lined up, not "Sharjah"
        self.assertEqual([c["name"] for c in by_key["causes.xlsx#edited"]["profiler_metadata"]["columns"]],
                         ["emirate_en", "05_value", "06_value"])

    def test_sheet_named_documentation_is_documentation(self):  # UAE Open Data: original / edited / documentation
        from crawlers.invenio.transformer import detect_regions
        codebook = [["emirate_en", "Name of the Emirate in English"]] + [[f"field_{i}", f"what field {i} holds"] for i in range(8)]
        self.assertEqual(detect_regions(codebook, "documentation", "farms.xlsx")["kind"], "doc")

    def test_group_of_workbooks_reads_every_data_sheet(self):  # one schema per dataset, like database tables
        import io
        from crawlers.invenio.crawler import archive_member_entries, group_job
        from crawlers.invenio.transformer import profile_member_group
        path = Path(self.tmp.name) / "runs.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for i in range(4):
                book = io.BytesIO()
                self.write_figures_workbook(book)
                archive.writestr(f"run_{i}.xlsx", book.getvalue())
        entry = {"dataset_id": f"{DOMAIN}:wb-rec:runs", "file_key": "runs.zip", "file_extension": "zip",
                 "file_size": path.stat().st_size, "file_url": str(path), "record": {"title": "Runs"}}
        with zipfile.ZipFile(path) as archive:
            members = archive_member_entries(entry, archive)
        records = profile_member_group(group_job("run_#.xlsx", members), opener=lambda url, size: zipfile.ZipFile(url))
        self.assertEqual(sorted([c["name"] for c in r["profiler_metadata"]["columns"]] for r in records),
                         [["strain", "lifespan", "n"], ["time", "signal"]])
        figures = next(r for r in records if r["profiler_metadata"]["columns"][0]["name"] == "time")
        self.assertEqual(figures["profiler_metadata"]["nb_rows"], 4 * 12)  # both sheets of every run

    def test_utf16_csv_is_read(self):  # Windows "Unicode text" exports
        from crawlers.invenio.transformer import normalize_table
        path = Path(self.tmp.name) / "utf16.csv"
        path.write_bytes("name,score\nAda,1\nGrace,2\n".encode("utf-16"))
        table = normalize_table(path, "csv")
        self.assertEqual(table.headers, ["name", "score"])
        self.assertEqual(table.rows, 2)

    def test_group_profile_from_a_sample_estimates_rows(self):
        from crawlers.invenio.crawler import group_job
        from crawlers.invenio.transformer import profile_member_group
        members = self.make_tile_zips([("austin", -97.7), ("miami", -80.2)])
        job = group_job("part.#.parquet", members, max_samples=4, full_scan_members=0)
        record = profile_member_group(job, opener=lambda url, size: zipfile.ZipFile(url))[0]
        self.assertTrue(record["profiler_metadata"]["nb_rows_estimated"])
        self.assertAlmostEqual(record["profiler_metadata"]["nb_rows"], 12 * 50, delta=12 * 50 * 0.1)
        self.assertEqual(record["source_record"]["member_group"]["sampled_parts"], 4)

    def test_geoparquet_bbox_and_index_columns(self):  # uMORPH: WKB geometry + GeoParquet bbox
        import json as _json
        import pyarrow as pa
        import pyarrow.parquet as pq
        from crawlers.invenio.transformer import normalize_table
        table = pa.table({"height": [3.0, 9.5], "geometry": [b"\x01", b"\x02"], "__null_dask_index__": [0, 1]})
        geo = {"primary_column": "geometry", "columns": {"geometry": {"encoding": "WKB", "bbox": [142.0, -40.0, 144.0, -38.0]}}}
        path = Path(self.tmp.name) / "geo.parquet"
        pq.write_table(table.replace_schema_metadata({b"geo": _json.dumps(geo).encode()}), path)
        normalized = normalize_table(path, "parquet")
        self.assertEqual(normalized.headers, ["height", "geometry"])
        self.assertEqual(normalized.geo_bbox, [142.0, -40.0, 144.0, -38.0])
        geo["columns"]["geometry"]["crs"] = None  # unknown CRS: don't trust the numbers
        pq.write_table(table.replace_schema_metadata({b"geo": _json.dumps(geo).encode()}), path)
        self.assertIsNone(normalize_table(path, "parquet").geo_bbox)

    def test_group_with_two_schemas_gives_two_datasets(self):
        from crawlers.invenio.crawler import group_job
        from crawlers.invenio.transformer import profile_member_group
        members = self.make_tile_zips([("reno", -119.8)])
        path = Path(self.tmp.name) / "other.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for j in range(3):
                buf = io.BytesIO()
                pd.DataFrame({"height": range(30), "floors": range(30)}).to_parquet(buf, index=False)
                archive.writestr(f"other/part.{j}.parquet", buf.getvalue())
        from crawlers.invenio.crawler import archive_member_entries
        entry = {"dataset_id": f"{DOMAIN}:tiles-rec:other", "file_key": "other.zip", "file_extension": "zip",
                 "file_size": path.stat().st_size, "file_url": str(path), "record": {"title": "Land use"}}
        with zipfile.ZipFile(path) as archive:
            members += archive_member_entries(entry, archive)
        job = group_job("part.#.parquet", members)
        records = profile_member_group(job, opener=lambda url, size: zipfile.ZipFile(url))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["id"], job["dataset_id"])  # the bigger schema keeps the group id
        self.assertTrue(records[1]["id"].startswith(job["dataset_id"] + ":"))
        self.assertEqual({r["archive_dataset_id"] for r in records}, {job["dataset_id"]})

    def test_stale_docs(self):
        from crawlers.invenio.crawler import stale_doc_ids
        discovered = [
            {"dataset_id": "d:r1:a.csv", "file_extension": "csv"},
            {"dataset_id": "d:r1:small.zip", "file_extension": "zip"},            # small archive job
            {"dataset_id": "d:r2:big.zip:m1", "file_extension": "parquet", "zip_member": "m1.parquet"},
        ]
        indexed = [
            {"id": "d:r1:a.csv"},                                                  # still there
            {"id": "d:r1:small.zip:x", "archive_dataset_id": "d:r1:small.zip"},    # member of a small archive
            {"id": "d:r2:big.zip:m1", "archive_dataset_id": "d:r2:big.zip"},       # selected member
            {"id": "d:r2:big.zip:m9", "archive_dataset_id": "d:r2:big.zip"},       # beyond the cap now
            {"id": "d:r3:gone.csv"},                                               # record deleted/restricted
            {"id": "d:r4:flaky.zip:y", "archive_dataset_id": "d:r4:flaky.zip"},    # zip unlisted this run
            {"id": "d:r5:group:abc:1f", "archive_dataset_id": "d:r5:group:abc"},   # second schema of a group
        ]
        discovered.append({"dataset_id": "d:r5:group:abc", "file_extension": "parquet", "member_group": {"pattern": "p.#"}})
        self.assertEqual(stale_doc_ids(indexed, discovered, {"d:r4:flaky.zip"}),
                         ["d:r2:big.zip:m9", "d:r3:gone.csv"])

    def test_superseded_archive_docs_are_removed(self):
        from unittest import mock
        from storage.arq_worker import remove_superseded_docs
        os_client, storage = mock.Mock(), mock.Mock()
        os_client.search.return_value = {"hits": {"hits": [{"_id": "g"}, {"_id": "g:old-schema"}]}}
        self.assertEqual(remove_superseded_docs(os_client, storage, "g", {"g"}), ["g:old-schema"])
        os_client.delete.assert_called_once()

    def test_discovery_keeps_zips(self):
        keys = [e["file_key"] for e in file_entries(invenio_record({"a.zip": 10**11, "b.csv": 10}), DOMAIN, 10**6)]
        self.assertEqual(keys, ["a.zip", "b.csv"])  # zips have no size cap: they're read in place


class CoverageTests(unittest.TestCase):
    def test_year_columns_give_a_time_range(self):  # UltraViolet: profiler missed a plain `Year` column
        rows = [{"Year": str(y), "Title": "x"} for y in range(2000, 2006)] + [{"Year": "2003.0", "Title": "y"}]
        self.assertEqual(temporal_from_year_columns(["Year", "Title"], rows), ("2000-01-01", "2005-12-31"))
        self.assertEqual(temporal_from_year_columns(["Count"], [{"Count": "2001"}]), (None, None))
        not_years = [{"year_code": v} for v in ["A1", "B2", "C3"]]
        self.assertEqual(temporal_from_year_columns(["year_code"], not_years), (None, None))

    def test_profiler_ranges_to_dates_and_bbox(self):
        output = {
            "temporal_coverage": [{"ranges": [{"range": {"gte": 0, "lte": 86400 * 366}}]}],
            "spatial_coverage": [{"ranges": [{"range": {"type": "envelope", "coordinates": [[-74.2, 40.9], [-73.7, 40.5]]}}]}],
        }
        self.assertEqual(temporal_from_profiler(output), ("1970-01-01", "1971-01-02"))
        self.assertEqual(bbox_from_profiler(output), [-74.2, 40.5, -73.7, 40.9])
        self.assertEqual(temporal_from_profiler({}), (None, None))
        self.assertIsNone(bbox_from_profiler({}))


class TransformerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        rng = np.random.default_rng(0)
        n = 300
        cls.frame = pd.DataFrame({
            "count": rng.integers(0, 100, n),
            "measure": rng.normal(10, 2, n).round(3),
            "date": pd.date_range("2020-01-01", periods=n).strftime("%Y-%m-%d"),
            "category": rng.choice(["low", "medium", "high"], n),
            "note": ["plain text value"] * n,
        })

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def profile(self, name: str, write) -> dict:
        path = self.dir / name
        write(path)
        return profile_local_file(path)

    def assert_profiled(self, record: dict) -> None:
        """No errors, the fixture's exact column names, and every data row (header not read as data)."""
        meta = record["profiler_metadata"]
        self.assertEqual(record["errors"], [])
        self.assertEqual([c["name"] for c in meta["columns"]], list(self.frame.columns))
        self.assertEqual(meta["nb_rows"], len(self.frame))
        # The profiler's streaming CSV-path mode, not the in-memory fallback (which a
        # polars upgrade or a normalization bug would silently trigger).
        self.assertEqual(meta.get("profiling_mode"), "full-file")

    def test_comma_csv(self):
        self.assert_profiled(self.profile("comma.csv", lambda p: self.frame.to_csv(p, index=False)))

    def test_semicolon_csv(self):  # found on CaltechDATA: read as one column before delimiter sniffing
        self.assert_profiled(self.profile("semi.csv", lambda p: self.frame.to_csv(p, index=False, sep=";")))

    def test_tsv(self):
        self.assert_profiled(self.profile("tabs.tsv", lambda p: self.frame.to_csv(p, index=False, sep="\t")))

    def test_windows_1252_csv(self):  # found on UltraViolet (xwvc0-mse16)
        frame = self.frame.assign(note="café – résumé")
        record = self.profile("cp1252.csv", lambda p: frame.to_csv(p, index=False, encoding="cp1252"))
        self.assert_profiled(record)
        self.assertIn("café – résumé", record["sample"])  # decoded, not replaced with U+FFFD

    def test_legacy_encodings_are_told_apart(self):  # UltraViolet yz98y-nkk86: one record, three encodings
        from crawlers.invenio.transformer import guess_encoding
        text = "Municipios de la Cartografía Geoestadística, Querétaro, Michoacán de Ocampo\n" * 20
        for encoding in ("cp1252", "mac_roman", "cp850"):
            self.assertEqual(guess_encoding(text.encode(encoding)), encoding)
        self.assertEqual(guess_encoding(text.encode("utf-8")), "utf-8-sig")

    def test_utf8_bom_csv(self):
        record = self.profile("bom.csv", lambda p: self.frame.to_csv(p, index=False, encoding="utf-8-sig"))
        self.assert_profiled(record)

    def test_xlsx(self):
        self.assert_profiled(self.profile("sheet.xlsx", lambda p: self.frame.to_excel(p, index=False)))

    def test_xlsx_with_empty_first_sheet(self):  # CaltechDATA: data on a later sheet
        def write(path):
            with pd.ExcelWriter(path) as writer:
                pd.DataFrame().to_excel(writer, sheet_name="About", index=False)
                self.frame.to_excel(writer, sheet_name="Data", index=False)
        self.assert_profiled(self.profile("two_sheets.xlsx", write))

    def test_gzipped_csv_and_tsv(self):  # CaltechDATA has ~170 .gz files
        import gzip
        for name, sep in (("data.csv.gz", ","), ("data.tsv.gz", "\t")):
            def write(path, sep=sep):
                with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
                    self.frame.to_csv(fh, index=False, sep=sep)
            self.assert_profiled(self.profile(name, write))

    def test_parquet(self):  # UltraViolet has ~34k Parquet files inside zips
        self.assert_profiled(self.profile("data.parquet", lambda p: self.frame.to_parquet(p, index=False)))

    def test_byte_cap_inside_quoted_multiline_field(self):  # found on UltraViolet: "EOF inside string"
        long_cell = '"' + ("line of text\n" * 40) + '"'
        body = "id,text\n" + "".join(f"{i},{long_cell}\n" for i in range(6000))  # > 2 MB
        record = self.profile("multiline.csv", lambda p: p.write_text(body))
        self.assertEqual(record["errors"], [])
        self.assertGreater(record["profiler_metadata"]["nb_rows"], 0)

    def test_very_wide_table_is_capped_but_all_names_kept(self):  # found on CaltechDATA (38k columns)
        wide = pd.DataFrame(np.ones((5, 1000)), columns=[f"gene_{i}" for i in range(1000)])
        record = self.profile("wide.csv", lambda p: wide.to_csv(p, index=False))
        meta = record["profiler_metadata"]
        self.assertEqual(meta["nb_columns"], 1000)
        self.assertEqual(len(meta["columns"]), MAX_PROFILED_COLUMNS)
        self.assertEqual(len(meta["attribute_keywords"]), 1000)
        self.assertEqual(meta["columns_truncated"], {"profiled": MAX_PROFILED_COLUMNS, "total": 1000})

    def test_no_fallback_bounding_box(self):  # repository data is global: no coordinates, no bbox
        record = self.profile("nocoords.csv", lambda p: self.frame.to_csv(p, index=False))
        self.assertNotIn("spatial_coverage", record)
        self.assertIsNone(record["profiler_metadata"]["spatial_bbox"])

    def test_lat_lon_gives_a_bounding_box(self):
        rng = np.random.default_rng(1)
        points = pd.DataFrame({"latitude": rng.uniform(40.5, 40.9, 50), "longitude": rng.uniform(-74.2, -73.7, 50)})
        record = self.profile("points.csv", lambda p: points.to_csv(p, index=False))
        self.assertIn("spatial_coverage", record)

    def test_temporal_coverage_comes_from_the_profiler(self):
        record = self.profile("dates.csv", lambda p: self.frame.to_csv(p, index=False))
        self.assertEqual(record["temporal_coverage"]["start"], "2020-01-01")
        self.assertEqual(record["temporal_coverage"]["end"], str((pd.Timestamp("2020-01-01") + pd.Timedelta(days=len(self.frame) - 1)).date()))

    def test_bare_years_do_not_get_todays_month_and_day(self):  # dateutil filled "1975" with today's date
        years = pd.DataFrame({"start_year": range(1975, 2000), "value": range(25)})
        record = self.profile("years.csv", lambda p: years.to_csv(p, index=False))
        start, end = record["temporal_coverage"]["start"], record["temporal_coverage"]["end"]
        self.assertTrue(start.startswith("1975"), start)
        self.assertTrue(end.startswith("1999"), end)
        self.assertEqual(_safe_datetime("1975").date().isoformat(), "1975-01-01")
        self.assertIsNone(_safe_datetime("12"))

    def test_lat_lon_bbox_matches_the_points(self):
        points = pd.DataFrame({"latitude": [40.5, 40.9, 40.7], "longitude": [-74.2, -73.7, -74.0], "v": [1, 2, 3]})
        record = self.profile("three_points.csv", lambda p: points.to_csv(p, index=False))
        west, south, east, north = record["profiler_metadata"]["spatial_bbox"]
        self.assertLessEqual(west, -74.2)
        self.assertGreaterEqual(east, -73.7)
        self.assertLessEqual(south, 40.5)
        self.assertGreaterEqual(north, 40.9)

    @unittest.skipUnless(geo_data(), "datamart-geo data not downloaded")
    def test_place_names_give_a_bounding_box(self):  # needs datamart-geo
        places = pd.DataFrame({"country": ["Kenya", "Uganda", "Tanzania", "Rwanda"] * 10, "value": range(40)})
        record = self.profile("countries.csv", lambda p: places.to_csv(p, index=False))
        west, south, east, north = record["profiler_metadata"]["spatial_bbox"]
        self.assertTrue(28 <= west <= 30 and 40 <= east <= 42 and -12 <= south <= -11 and 4 <= north <= 6, (west, south, east, north))

    @unittest.skipUnless(geo_data(), "datamart-geo data not downloaded")
    def test_numeric_columns_are_never_geocoded(self):  # UltraViolet: rates resolved to a province of Iran
        output = {"columns": [{"name": "rate", "semantic_types": ["http://schema.org/AdministrativeArea"]}]}
        rows = [{"rate": v} for v in ["7", "10.5", "5.7", "6.2", "13", "21.1"]]
        self.assertIsNone(admin_bbox(output, rows))

    def test_whole_file_time_range_when_sorted_by_date(self):  # the first 500 rows covered ~2% of this
        n = 20000
        frame = pd.DataFrame({"when": pd.date_range("2001-01-01", periods=n, freq="h").strftime("%Y-%m-%d %H:%M"),
                              "value": range(n)})
        record = self.profile("sorted_by_time.csv", lambda p: frame.to_csv(p, index=False))
        self.assertEqual(record["profiler_metadata"]["nb_rows"], n)
        self.assertEqual(record["temporal_coverage"], {"start": "2001-01-01", "end": "2003-04-14"})

    def test_whole_file_bbox_when_sorted_by_place(self):
        lat = np.linspace(-30.0, 60.0, 8000)
        frame = pd.DataFrame({"latitude": lat, "longitude": np.linspace(-120.0, 100.0, 8000), "v": range(8000)})
        record = self.profile("sorted_by_lat.csv", lambda p: frame.to_csv(p, index=False))
        west, south, east, north = record["profiler_metadata"]["spatial_bbox"]
        # The box spans the whole file, not the rows read first. atlas-profiler 0.1.0 builds it from
        # the 0.1% and 99.9% quantiles (ENVELOPE_QUANTILES), so stray points and (0, 0) placeholders
        # don't stretch it: here that trims about 0.2 degrees of longitude off each side.
        lon_lo, lon_hi = np.quantile(frame["longitude"], [0.001, 0.999])
        lat_lo, lat_hi = np.quantile(frame["latitude"], [0.001, 0.999])
        self.assertTrue(south <= lat_lo + 0.01 and north >= lat_hi - 0.01 and west <= lon_lo + 0.01 and east >= lon_hi - 0.01,
                        (west, south, east, north))

    @unittest.skipUnless(geo_data(), "datamart-geo data not downloaded")
    def test_place_names_after_the_first_rows_count(self):
        names = ["Kenya"] * 600 + ["Uganda", "Tanzania", "Rwanda", "Nigeria", "Ghana"] * 100
        frame = pd.DataFrame({"country": names, "value": range(len(names))})
        record = self.profile("late_places.csv", lambda p: frame.to_csv(p, index=False))
        west, south, east, north = record["profiler_metadata"]["spatial_bbox"]
        self.assertLess(west, 0)  # Ghana and Nigeria are west of the prime meridian / at 3°E: only in rows 600+

    def test_written_missing_values_keep_numbers_numeric(self):  # UltraViolet DHL files: literal "NULL"
        values = [str(i * 1.5) for i in range(400)] + ["NULL", "NA", "n/a", "NaN"] * 25
        frame = pd.DataFrame({"score": values, "id": range(len(values))})
        record = self.profile("nulls.csv", lambda p: frame.to_csv(p, index=False))
        column = next(c for c in record["profiler_metadata"]["columns"] if c["name"] == "score")
        self.assertTrue(column["structural_type"].endswith("Float"), column["structural_type"])

    def test_semicolon_file_counts_every_row(self):
        frame = pd.DataFrame({"a": range(3000), "b": ["x;y"] * 3000})  # a quoted separator inside values too
        record = self.profile("semi_big.csv", lambda p: frame.to_csv(p, index=False, sep=";"))
        self.assertEqual(record["profiler_metadata"]["nb_rows"], 3000)
        self.assertEqual([c["name"] for c in record["profiler_metadata"]["columns"]], ["a", "b"])

    def test_title_rows_above_header(self):  # was a known gap: the header was assumed to be on row 1
        preamble = "Survey of permits 2020\nSource: NYC DOB\n\n"
        record = self.profile("preamble.csv", lambda p: p.write_text(preamble + self.frame.to_csv(index=False)))
        self.assert_profiled(record)


if __name__ == "__main__":
    unittest.main()



class CodebookTests(unittest.TestCase):
    """Value labels from documentation mark coded columns categorical (codebook.py)."""

    def test_redcap_codebook(self):  # label before code, one variable per block
        from crawlers.invenio.codebook import value_labels
        doc = ("Variable Name,Variable Label,Answer Label,Answer Code,Variable Type\n"
               "marital,Marital status,,,Numeric\n,,Single,1,\n,,Married,2,\n,,Widowed,3,\n"
               "hhadults,Adults in household,Open ended,,Numeric\n").encode()
        found = value_labels([("Codebook.csv", doc)], ["marital", "hhadults"])
        self.assertEqual(found["marital"]["labels"], {"1": "Single", "2": "Married", "3": "Widowed"})
        self.assertNotIn("hhadults", found)  # a count: no labels, stays numeric

    def test_label_column_codebook(self):  # "Column Label | Values | Value Labels" layout, range labels
        from crawlers.invenio.codebook import value_labels
        doc = ("Column,Description,Column Label,Values,Value Labels\n"
               "B,Age group,AgeCat,1,18-29\n,,,2,30-39\n,,,3,40+\n"
               "C,Gender,Gender,1,Female\n,,,2,Male\n").encode()
        found = value_labels([("codebook.csv", doc)], ["AgeCat", "Gender"])
        self.assertEqual(found["AgeCat"]["labels"], {"1": "18-29", "2": "30-39", "3": "40+"})
        self.assertEqual(found["Gender"]["labels"], {"1": "Female", "2": "Male"})

    def test_readme_text(self):
        from crawlers.invenio.codebook import value_labels
        doc = b"make_plan: How certain are you?\n  1 (very uncertain)\n  5 (very certain)\nage: years\n"
        found = value_labels([("README.txt", doc)], ["make_plan", "age"])
        self.assertEqual(set(found["make_plan"]["labels"]), {"1", "5"})
        self.assertNotIn("age", found)

    def test_documented_codes_become_categorical(self):
        from crawlers.invenio.codebook import apply_value_labels
        output = {"columns": [
            {"name": "gender", "structural_type": "http://schema.org/Integer", "semantic_types": ["http://schema.org/Boolean"]},
            {"name": "note", "structural_type": "http://schema.org/Text", "semantic_types": []}]}
        documented = {"gender": {"labels": {"0": "Male", "1": "Female", "2": "Other"}, "source": "cb.csv"},
                      "note": {"labels": {"1": "a", "2": "b"}, "source": "cb.csv"}}
        output["columns"].append({"name": "depth_index", "structural_type": "http://schema.org/Float", "semantic_types": []})
        documented["depth_index"] = {"labels": {"0": "no flows", "1": "frictionless"}, "source": "README.txt"}
        self.assertEqual(apply_value_labels(output, documented), 1)  # text and float columns untouched
        gender = output["columns"][0]
        self.assertEqual(gender["semantic_types"], ["http://schema.org/Enumeration"])  # 3 options: not yes/no
        self.assertEqual(gender["value_labels_text"], "Male; Female; Other")

    def test_local_file_uses_its_codebook(self):
        tmp = Path(tempfile.mkdtemp())
        pd.DataFrame({"marital": [1, 2, 3, 1, 2] * 10, "visits": [0, 1, 2, 3, 4] * 10}).to_csv(tmp / "data.csv", index=False)
        (tmp / "codebook.csv").write_text("Variable,Label,Code\nmarital,,\n,Single,1\n,Married,2\n,Widowed,3\n")
        record = profile_local_file(tmp / "data.csv", {"local_documentation": [str(tmp / "codebook.csv")]})
        columns = {c["name"]: c for c in record["profiler_metadata"]["columns"]}
        self.assertIn("http://schema.org/Enumeration", columns["marital"]["semantic_types"])
        self.assertNotIn("value_labels", columns["visits"])
        self.assertIn("Single; Married; Widowed", record["profiler_metadata"]["attribute_keywords"])  # searchable

    def test_discovery_lists_documentation(self):
        record = invenio_record({"data.csv": 10, "README.md": 10, "codebook.xlsx": 10, "paper.pdf": 10})
        docs = file_entries(record, DOMAIN, max_file_bytes=10**6)[0]["record"]["documentation"]
        self.assertEqual(sorted(d["key"] for d in docs), ["README.md", "codebook.xlsx"])


class LookupTests(unittest.TestCase):
    """Exact lookups: US ZIP codes to a box, identifier schemes by check digit."""

    def test_zip_codes_give_a_bounding_box(self):  # UltraViolet avp10-a8h86: zips had no box
        from crawlers.coverage import zip_bbox
        output = {"columns": [{"name": "Zip Code"}, {"name": "cases"}]}
        rows = [{"Zip Code": z, "cases": "10003"} for z in ("10003", "10011", "2139", "02139-4307")]
        bbox = zip_bbox(output, rows)
        self.assertTrue(-74.1 < bbox[0] < -73.9 and -71.2 < bbox[2] < -71.0)  # Manhattan to Cambridge, MA
        self.assertTrue(40.6 < bbox[1] < 40.8 and 42.3 < bbox[3] < 42.5)

    def test_zip_box_needs_a_zip_name_and_known_zips(self):
        from crawlers.coverage import zip_bbox
        self.assertIsNone(zip_bbox({"columns": [{"name": "count"}]}, [{"count": "10003"}] * 3))
        self.assertIsNone(zip_bbox({"columns": [{"name": "zip"}]}, [{"zip": v} for v in ("00000", "99999", "x")]))

    def test_identifier_schemes(self):
        from crawlers.identifiers import identifier_scheme
        self.assertEqual(identifier_scheme(["No ISBN", "0-306-40615-2", "978-3-16-148410-0", "0-19-852663-6"]), "ISBN")
        self.assertEqual(identifier_scheme(["0317-8471", "2049-3630", "1050-124X"]), "ISSN")
        self.assertEqual(identifier_scheme(["0000-0002-1825-0097", "0000-0001-5109-3700", "0000-0002-1694-233X"]), "ORCID")
        self.assertEqual(identifier_scheme(["10.1000/xyz", "doi:10.5281/zenodo.1", "https://doi.org/10.1038/nphys1170"]), "DOI")
        self.assertIsNone(identifier_scheme(["1", "2", "3", "4"]))
        self.assertIsNone(identifier_scheme(["0-306-40615-3", "978-3-16-148410-1", "0-19-852663-7"]))  # bad check digits

    def test_identifier_columns_are_searchable(self):
        tmp = Path(tempfile.mkdtemp())
        pd.DataFrame({"title": ["a", "b", "c"], "ISBN": ["0-306-40615-2", "978-3-16-148410-0", "0-19-852663-6"]}
                     ).to_csv(tmp / "books.csv", index=False)
        record = profile_local_file(tmp / "books.csv")
        columns = {c["name"]: c for c in record["profiler_metadata"]["columns"]}
        self.assertEqual(columns["ISBN"]["identifier_scheme"], "ISBN")
        self.assertIn("ISBN", record["profiler_metadata"]["attribute_keywords"])


class FormatTests(unittest.TestCase):
    """Shapefiles (in zips), GeoJSON and Stata (crawlers/invenio/formats.py)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def write_shapefile(self, stem: Path, epsg: int | None):
        import shapefile
        from pyproj import CRS, Transformer
        with shapefile.Writer(str(stem), shapeType=shapefile.POINT) as w:
            w.field("name", "C")
            w.field("capacity", "N")
            to_crs = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True) if epsg else None
            for name, lon, lat, cap in (("PS 1", -74.0, 40.71, 300), ("PS 2", -73.9, 40.85, 450), ("PS 3", -73.95, 40.6, 120)):
                x, y = to_crs.transform(lon, lat) if to_crs else (lon, lat)
                w.point(x, y)
                w.record(name, cap)
        if epsg:
            Path(str(stem) + ".prj").write_text(CRS.from_epsg(epsg).to_wkt())

    def test_projected_shapefile_in_a_zip(self):  # NYU SDR layers are in NY State Plane (EPSG:2263, feet)
        self.write_shapefile(self.tmp / "schools", 2263)
        path = self.tmp / "layer.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for ext in ("shp", "shx", "dbf", "prj"):
                archive.write(self.tmp / f"schools.{ext}", f"nyu_2451_1/schools.{ext}")
            archive.writestr("nyu_2451_1/schools_iso.xml", "<xml/>")
        records = profile_archive(path, {"dataset_id": "t:layer", "file_key": "layer.zip", "record": {"title": "NYC"}})
        self.assertEqual(len(records), 1)
        pm = records[0]["profiler_metadata"]
        self.assertEqual((pm["nb_rows"], pm["geometry_type"]), (3, "POINT"))
        self.assertEqual([c["name"] for c in pm["columns"]], ["name", "capacity"])
        west, south, east, north = pm["spatial_bbox"]
        self.assertAlmostEqual(west, -74.0, places=3)
        self.assertAlmostEqual(north, 40.85, places=3)

    def test_shapefile_without_dbf_is_skipped(self):
        path = self.tmp / "geom_only.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("a.shp", b"x")
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(select_archive_members(archive)[1], 0)

    def test_geojson(self):  # UltraViolet zamja-26h98
        import json
        features = [{"type": "Feature", "properties": {"city": "Austin", "jobs": 120},
                     "geometry": {"type": "Polygon", "coordinates": [[[-97.8, 30.2], [-97.6, 30.2], [-97.6, 30.4], [-97.8, 30.2]]]}},
                    {"type": "Feature", "properties": {"city": "Boston", "jobs": 90, "note": "x"},
                     "geometry": {"type": "Point", "coordinates": [-71.06, 42.36]}}]
        path = self.tmp / "centers.geojson"
        path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
        record = profile_local_file(path)
        pm = record["profiler_metadata"]
        self.assertEqual(pm["nb_rows"], 2)
        self.assertEqual([c["name"] for c in pm["columns"]], ["city", "jobs", "note"])
        self.assertEqual(pm["spatial_bbox"], [-97.8, 30.2, -71.06, 42.36])

    def test_stata_value_labels(self):  # UltraViolet d8z0p-brn64 ships a .dta next to its CSV
        frame = pd.DataFrame({"marital": [1, 2, 3, 1] * 5, "visits": [0, 1, 2, 3] * 5})
        frame.to_stata(self.tmp / "survey.dta", write_index=False,
                       value_labels={"marital": {1: "Single", 2: "Married", 3: "Widowed"}})
        record = profile_local_file(self.tmp / "survey.dta")
        columns = {c["name"]: c for c in record["profiler_metadata"]["columns"]}
        self.assertEqual(record["profiler_metadata"]["nb_rows"], 20)
        self.assertEqual(columns["marital"]["value_labels_text"], "Single; Married; Widowed")
        self.assertNotIn("value_labels", columns["visits"])
        frame.to_csv(self.tmp / "survey.csv", index=False)  # the .dta as the CSV's codebook
        record = profile_local_file(self.tmp / "survey.csv", {"local_documentation": [str(self.tmp / "survey.dta")]})
        columns = {c["name"]: c for c in record["profiler_metadata"]["columns"]}
        self.assertEqual(columns["marital"]["value_labels_source"], "survey.dta")

    def test_one_table_in_several_formats_is_indexed_once(self):
        record = invenio_record({"KS_data.csv": 10, "KS_data.xlsx": 10, "study.csv": 10, "study.dta": 10,
                                 "bias.dta": 10, "nyu_2451_1_Roads.zip": 10, "nyu_2451_1_WGS84_Roads.zip": 10})
        entries = file_entries(record, DOMAIN, max_file_bytes=10**6)
        self.assertEqual(sorted(e["file_key"] for e in entries),
                         ["KS_data.csv", "bias.dta", "nyu_2451_1_WGS84_Roads.zip", "study.csv"])
        docs = {d["key"] for d in entries[0]["record"]["documentation"]}
        self.assertTrue({"study.dta", "bias.dta"} <= docs)  # Stata files double as codebooks


class SpectrumTests(unittest.TestCase):
    """JCAMP-DX spectra (NYU conservation FTIR): one dataset per record, a row per spectrum."""

    NICOLET = (
        "##TITLE=21-044 Item 4 Red Balloon (Fragment) Vulcanized Rubber?\r\n##JCAMP-DX=5.01  $$ Nicolet v. 970\r\n"
        "##DATATYPE=INFRARED SPECTRUM\r\n##LONGDATE=2021/06/04\r\n##TIME=15:07:41\r\n"
        "##SPECTROMETER/DATA SYSTEM=Nicolet iS5\r\n##DATA PROCESSING=\r\nRatio against background\r\n"
        "%Transmittance->Absorbance\r\n##XUNITS=1/CM\r\n##FIRSTX=400.156891\r\n##NPOINTS=7468\r\n"
        "##XYDATA=(X++(Y..Y))\r\n400.157 11383855 11386644\r\n##TITLE=not a header field\r\n##END=\r\n")

    def test_header(self):
        from crawlers.invenio.formats import read_jcamp_header, read_spectra
        fields = read_jcamp_header(self.NICOLET)
        self.assertEqual(fields["JCAMP-DX"], "5.01")  # $$ comment dropped
        self.assertEqual(fields["DATA PROCESSING"], "Ratio against background; %Transmittance->Absorbance")
        self.assertEqual(fields["TITLE"], "21-044 Item 4 Red Balloon (Fragment) Vulcanized Rubber?")  # data block not read
        row = dict(zip(*[(r := read_spectra([("a.JDX", fields)])).header, list(r.rows)[0]]))
        self.assertEqual((row["file"], row["measured"], row["x_units"], row["points"]),
                         ("a.JDX", "2021-06-04T15:07:41", "1/CM", "7468"))

    def test_spectra_are_one_entry_per_record(self):
        entries = file_entries(invenio_record({"a.JDX": 10, "b.jdx": 10, "README.md": 10}), DOMAIN, max_file_bytes=10**6)
        self.assertEqual([(e["file_key"], len(e["spectra"])) for e in entries], [("2 spectra (JCAMP-DX)", 2)])

    def test_profiled_with_sample_names_searchable(self):
        from crawlers.invenio.formats import read_jcamp_header
        from crawlers.invenio.transformer import profile_spectra
        second = self.NICOLET.replace("Red Balloon (Fragment) Vulcanized Rubber?", "yellow beads").replace("06/04", "06/16")
        record = profile_spectra([("a.JDX", read_jcamp_header(self.NICOLET)), ("b.JDX", read_jcamp_header(second))],
                                 {"dataset_id": "uv:r:spectra", "file_key": "2 spectra (JCAMP-DX)"})
        self.assertEqual(record["profiler_metadata"]["nb_rows"], 2)
        self.assertEqual(record["temporal_coverage"]["start"][:10], "2021-06-04")
        self.assertEqual(record["temporal_coverage"]["end"][:10], "2021-06-16")
        self.assertIn("21-044 Item 4 yellow beads", record["profiler_metadata"]["attribute_keywords"])
        reference = self.NICOLET.replace("2021/06/04", "2017/02/28")
        record = profile_spectra([("a.JDX", read_jcamp_header(self.NICOLET)),
                                  ("a_LibraryMatch.JDX", read_jcamp_header(reference))],
                                 {"dataset_id": "uv:r:spectra", "file_key": "2 spectra (JCAMP-DX)"})
        self.assertEqual(record["temporal_coverage"]["start"][:10], "2021-06-04")  # the library spectrum's 2017 date is left out


class DatabaseTests(unittest.TestCase):
    """SQLite / SpatiaLite / GeoPackage: one dataset per table (formats.py, profile_database)."""

    @staticmethod
    def spatialite_point(lon: float, lat: float, srid: int = 4326) -> bytes:
        import struct
        mbr = struct.pack("<4d", lon, lat, lon, lat)
        return bytes([0, 1]) + struct.pack("<i", srid) + mbr + bytes([0x7C]) + struct.pack("<i2d", 1, lon, lat) + bytes([0xFE])

    def make_db(self, path: Path):
        import sqlite3
        con = sqlite3.connect(path)
        con.execute("create table geometry_columns (f_table_name text, f_geometry_column text, srid int)")
        con.execute("insert into geometry_columns values ('stations', 'geometry', 4326)")
        con.execute("create table stations (stop_id text, name text, geometry blob)")
        con.executemany("insert into stations values (?, ?, ?)",
                        [(f"s{i}", f"Station {i}", self.spatialite_point(-74.0 + i / 10, 40.6 + i / 20)) for i in range(5)])
        con.execute("create table tract_census (geoid text, pop int, hshd int)")
        con.executemany("insert into tract_census values (?, ?, ?)", [(f"36061{i:06d}", 1000 + i, 400 + i) for i in range(30)])
        con.execute("create table spatial_ref_sys (srid int, auth_name text)")
        con.execute("create table idx_stations_geometry (pkid int)")
        con.execute("create view big_tracts as select geoid, pop from tract_census where pop > 1010")
        con.commit()
        con.close()

    def test_tables_views_and_extent(self):
        from crawlers.invenio.formats import database_tables, read_database_table
        path = Path(tempfile.mkdtemp()) / "gdb.sqlite"
        self.make_db(path)
        self.assertEqual(database_tables(path), ["big_tracts", "stations", "tract_census"])  # system tables skipped
        stations = read_database_table(path, "stations")
        self.assertEqual(stations.header, ["stop_id", "name"])  # geometry blob not profiled
        self.assertEqual(len(list(stations.rows)), 5)
        for got, want in zip(stations.bbox, [-74.0, 40.6, -73.6, 40.8]):
            self.assertAlmostEqual(got, want)
        self.assertIsNone(read_database_table(path, "tract_census").bbox)

    def test_database_in_a_zip_gives_one_dataset_per_table(self):
        tmp = Path(tempfile.mkdtemp())
        self.make_db(tmp / "gdb.sqlite")
        with zipfile.ZipFile(tmp / "gdb.zip", "w") as archive:
            archive.write(tmp / "gdb.sqlite", "nyc/gdb.sqlite")
        records = profile_archive(tmp / "gdb.zip", {"dataset_id": "t:gdb", "file_key": "gdb.zip", "record": {"title": "NYC"}})
        by_table = {r["source_record"]["database"]["table"]: r for r in records}
        self.assertEqual(sorted(by_table), ["big_tracts", "stations", "tract_census"])
        self.assertEqual(by_table["tract_census"]["profiler_metadata"]["nb_rows"], 30)
        self.assertEqual(by_table["stations"]["source_record"]["file_key"], "gdb.zip/nyc/gdb.sqlite#stations")
        self.assertEqual({r["archive_dataset_id"] for r in records}, {"t:gdb"})
        self.assertEqual(len({r["id"] for r in records}), 3)
        self.assertIsNotNone(by_table["stations"]["profiler_metadata"]["spatial_bbox"])


class CarryOverTests(unittest.TestCase):
    """A re-profiled dataset keeps its stored AutoDDG text when none was generated."""

    def test_failed_generation_keeps_stored_text(self):
        import io
        import json
        from unittest import mock

        from storage import arq_worker

        stored = io.BytesIO(json.dumps({"autoddg_description": "old text"}).encode())
        stored.release_conn = lambda: None
        with mock.patch.object(arq_worker, "get_heavy_profile_object", return_value=(stored, None)):
            # AutoDDG on but the gateway failed: no fields on the new record.
            self.assertEqual(arq_worker.carry_over_autoddg({"id": "x"}, None)["autoddg_description"], "old text")
            fresh = arq_worker.carry_over_autoddg({"id": "x", "autoddg_description": "new"}, None)
            self.assertEqual(fresh["autoddg_description"], "new")


def minimal_pdf(lines: list[str]) -> bytes:
    """A one-page PDF with a text layer (Helvetica), for codebook tests."""
    stream = "BT /F1 11 Tf 72 720 Td 14 TL " + " ".join(f"({l}) '" for l in lines) + " ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               "/Resources << /Font << /F1 5 0 R >> >> >>",
               f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


class PdfCodebookTests(unittest.TestCase):
    def test_labels_from_a_pdf_readme(self):
        from crawlers.invenio.codebook import is_documentation, value_labels
        pdf = minimal_pdf(["Variables", "status: 1 = Active, 2 = Closed, 3 = Pending", "rooms: number of rooms"])
        self.assertTrue(is_documentation("Survey_README.pdf"))
        found = value_labels([("Survey_README.pdf", pdf)], ["status", "rooms"])
        self.assertEqual(found["status"]["labels"], {"1": "Active", "2": "Closed", "3": "Pending"})
        self.assertNotIn("rooms", found)

    def test_broken_pdf_is_skipped(self):
        from crawlers.invenio.codebook import value_labels
        self.assertEqual(value_labels([("README.pdf", b"%PDF-1.4 not really")], ["status"]), {})


class TooLargeTests(unittest.TestCase):
    """Members over the size cap are final: a stamped metadata-only doc, never re-queued."""

    def test_zip_of_only_oversized_members_gives_metadata_docs(self):
        from unittest import mock

        from crawlers.invenio import transformer
        path = Path(tempfile.mkdtemp()) / "sales.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("sales/sales_2018.csv", "price,borough\n" + "100,1\n" * 500)
        meta = {"dataset_id": "uv:r:sales", "file_key": "sales.zip", "file_url": "https://x/sales.zip",
                "record": {"title": "Real Estate Sales", "landing_url": "https://x/r"}}
        with mock.patch.object(transformer, "MAX_FILE_BYTES", 100), mock.patch.object(transformer, "MAX_SPREADSHEET_BYTES", 100):
            records = profile_archive(path, meta)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["archive_dataset_id"], "uv:r:sales")
        self.assertIn("not profiled", records[0]["errors"][0])
        self.assertEqual(records[0]["title"], "Real Estate Sales: sales.zip/sales/sales_2018.csv")


class Utf16CodebookTests(unittest.TestCase):
    def test_utf16_text_codebook(self):
        from crawlers.invenio.codebook import value_labels
        doc = "status: 0 = Open, 1 = Closed\r\n".encode("utf-16")  # BOM + UTF-16LE, as Notepad writes it
        self.assertEqual(value_labels([("codebook.txt", doc)], ["status"])["status"]["labels"], {"0": "Open", "1": "Closed"})


class SemanticTypeTests(unittest.TestCase):
    def test_labels_on_columns_and_in_keywords(self):
        from storage.semantic_types import apply_semantic_types, column_listing, parse_reply
        labels = parse_reply('```json\n{"zip": "US ZIP code", "Score": "agreement scale 1-5"}\n```\nnote')
        record = {"profiler_metadata": {"columns": [{"name": "zip"}, {"name": "score"}, {"name": "id"}],
                                        "attribute_keywords": ["zip", "score", "id"]}}
        self.assertEqual(apply_semantic_types(record, labels), 2)
        cols = record["profiler_metadata"]["columns"]
        self.assertEqual(cols[1]["semantic_type_label"], "agreement scale 1-5")  # matched case-insensitively
        self.assertNotIn("semantic_type_label", cols[2])
        self.assertIn("US ZIP code", record["profiler_metadata"]["attribute_keywords"])
        self.assertIn("- zip: 10003, 11201", column_listing("zip,score\n10003,1\n11201,5\n10003,\n"))

    @staticmethod
    def _fake_client(broken_calls=()):
        """Answers each typer call with a label per listed column; calls in broken_calls return bad JSON."""
        import json
        import re
        from types import SimpleNamespace

        calls = []

        def create(**kw):
            prompt = kw["messages"][-1]["content"]
            calls.append(prompt)
            listed = re.findall(r"^- ([^:]+):", prompt, re.M)
            content = '{"oops": ' if len(calls) in broken_calls else json.dumps({c: f"type of {c}" for c in listed})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        return client, calls

    def test_every_column_is_typed_in_batches(self):  # wide tables used to stop at 80 columns
        from storage.semantic_types import COLUMNS_PER_CALL, infer_semantic_types
        sample = ",".join(f"q{i}" for i in range(230)) + "\n" + ",".join("1" for _ in range(230)) + "\n"
        client, calls = self._fake_client()
        labels = infer_semantic_types(client, sample, "survey")
        self.assertEqual(len(labels), 230)
        self.assertEqual(len(calls), -(-230 // COLUMNS_PER_CALL))  # 3 calls of at most 80
        self.assertIn("Other columns of the table", calls[0])
        self.assertIn("q200", calls[0].split("Columns (name")[0])  # later columns given as context

    def test_a_failed_batch_keeps_the_others(self):
        from storage.semantic_types import infer_semantic_types
        sample = ",".join(f"q{i}" for i in range(230)) + "\n" + ",".join("1" for _ in range(230)) + "\n"
        client, _ = self._fake_client(broken_calls={2})
        labels = infer_semantic_types(client, sample, "survey")
        self.assertEqual(len(labels), 150)  # batches 1 and 3
        self.assertNotIn("q100", labels)

    def test_binary_tables_are_not_sent(self):
        from storage.semantic_types import attach_semantic_types, readable_columns
        binary = "SQLite format 3\x00\x10\x00\x01GPKG\x00\x00\n\x00\x00\x00\n"  # a GeoPackage read as CSV
        self.assertFalse(readable_columns(binary))
        self.assertFalse(readable_columns(("x" * 300) + ",b\n1,2\n"))
        self.assertTrue(readable_columns("zip,score\n10003,1\n"))
        client, calls = self._fake_client()
        record = {"id": "g", "sample": binary, "profiler_metadata": {"columns": [{"name": "SQLite format 3"}]}}
        attach_semantic_types(record, client)
        self.assertEqual(calls, [])  # no paid call for a table the model can't read

    def test_narrow_table_is_one_call_without_context(self):
        from storage.semantic_types import infer_semantic_types
        client, calls = self._fake_client()
        self.assertEqual(infer_semantic_types(client, "zip,score\n10003,1\n", "t"), {"zip": "type of zip", "score": "type of score"})
        self.assertEqual(len(calls), 1)
        self.assertNotIn("Other columns", calls[0])

    def test_carry_over_keeps_type_labels(self):
        import io
        import json
        from unittest import mock

        from storage import arq_worker
        previous = {"autoddg_description": "old", "profiler_metadata": {"columns": [{"name": "zip", "semantic_type_label": "US ZIP code"}]}}
        stored = io.BytesIO(json.dumps(previous).encode())
        stored.release_conn = lambda: None
        record = {"id": "x", "autoddg_description": "new", "profiler_metadata": {"columns": [{"name": "zip"}]}}
        with mock.patch.object(arq_worker, "get_heavy_profile_object", return_value=(stored, None)):
            out = arq_worker.carry_over_autoddg(record, None)
        self.assertEqual(out["autoddg_description"], "new")
        self.assertEqual(out["profiler_metadata"]["columns"][0]["semantic_type_label"], "US ZIP code")


class SpectrumPeakTests(unittest.TestCase):
    def test_peaks_from_affn_data(self):
        import math
        from crawlers.invenio.formats import read_jcamp_header, spectrum_peaks
        xs = [400 + 2 * k for k in range(1801)]  # 400..4000 cm-1
        ys = [0.1 + math.exp(-((x - 1730) / 8) ** 2) + 0.6 * math.exp(-((x - 2920) / 10) ** 2)
              + 0.9 * math.exp(-((x - 2350) / 6) ** 2) for x in xs]  # 2350: CO2, ignored
        lines = [f"{xs[k]} " + " ".join(str(round(y * 1e6)) for y in ys[k:k + 5]) for k in range(0, len(xs), 5)]
        text = ("##TITLE=t\n##XUNITS=1/CM\n##YUNITS=ABSORBANCE\n##FIRSTX=400\n##DELTAX=2\n##YFACTOR=1E-6\n"
                "##XYDATA=(X++(Y..Y))\n" + "\n".join(lines) + "\n##END=\n")
        self.assertEqual(spectrum_peaks(text, read_jcamp_header(text)).split(", ")[:2], ["1730", "2920"])


class DatabasePruneTests(unittest.TestCase):
    def test_database_tables_are_not_stale(self):
        """Tables hang off the database job's id (loose file, or member of a large zip)."""
        from crawlers.invenio.crawler import stale_doc_ids
        discovered = [{"dataset_id": "d:r:zip:m1", "file_extension": "sqlite", "zip_member": "nyc/gdb.sqlite"},
                      {"dataset_id": "d:r2:f1", "file_extension": "gpkg"}]
        indexed = [{"id": "d:r:zip:m1:aaa", "archive_dataset_id": "d:r:zip:m1"},
                   {"id": "d:r2:f1:bbb", "archive_dataset_id": "d:r2:f1"},
                   {"id": "d:r3:gone:ccc", "archive_dataset_id": "d:r3:gone"}]
        self.assertEqual(stale_doc_ids(indexed, discovered), ["d:r3:gone:ccc"])

    def test_workbook_datasets_are_not_stale(self):  # a workbook's per-dataset docs hang off its job's id
        from crawlers.invenio.crawler import stale_doc_ids
        discovered = [{"dataset_id": "d:r:wb", "file_extension": "xlsx"},
                      {"dataset_id": "d:r:z:m", "file_extension": "xlsx", "zip_member": "m.xlsx"}]  # in a large zip
        indexed = [{"id": "d:r:wb"}, {"id": "d:r:wb:aaa", "archive_dataset_id": "d:r:wb"},
                   {"id": "d:r:z:m:ccc", "archive_dataset_id": "d:r:z:m"},
                   {"id": "d:r9:old:bbb", "archive_dataset_id": "d:r9:old"}]
        self.assertEqual(stale_doc_ids(indexed, discovered), ["d:r9:old:bbb"])


class TooLargeDatabaseTests(unittest.TestCase):
    def test_oversized_database_gets_a_linked_metadata_doc(self):
        from crawlers.invenio.transformer import too_large_database_record
        meta = {"dataset_id": "d:r:zip:m1", "file_key": "sales.zip/sales.sqlite", "record": {"title": "Sales"}}
        doc = too_large_database_record(meta, "member is larger than the 200-byte limit")
        self.assertEqual((doc["id"], doc["archive_dataset_id"]), ("d:r:zip:m1", "d:r:zip:m1"))
        self.assertEqual(doc["title"], "Sales: sales.zip/sales.sqlite")


def minimal_geotiff(width=10, height=5, lon=-74.1, lat=40.9, step=0.01) -> bytes:
    """A little-endian GeoTIFF header (no pixel data needed for header reading), WGS84."""
    import struct
    short = [(256, width), (257, height), (277, 1), (258, 32), (339, 3)]
    blobs = [(33550, 12, [step, step, 0.0]), (33922, 12, [0, 0, 0, lon, lat, 0]),
             (34735, 3, [1, 1, 0, 1, 2048, 0, 1, 4326])]
    n = len(short) + len(blobs)
    data_off, body, entries = 8 + 2 + n * 12 + 4, b"", []
    for tag, value in short:
        entries.append((tag, struct.pack("<HHI", tag, 3, 1) + struct.pack("<H", value) + b"\0\0"))
    for tag, typ, values in blobs:
        blob = struct.pack("<" + {12: "d", 3: "H"}[typ] * len(values), *values)
        entries.append((tag, struct.pack("<HHII", tag, typ, len(values), data_off + len(body))))
        body += blob
    ifd = b"".join(e for _, e in sorted(entries))
    return b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", n) + ifd + b"\0\0\0\0" + body


class TiffTests(unittest.TestCase):
    def test_geotiff_header_gives_a_raster_with_extent(self):
        from crawlers.invenio.formats import read_tiff_header
        from crawlers.invenio.transformer import tiff_record
        tags = read_tiff_header(io.BytesIO(minimal_geotiff()))
        record = tiff_record({"dataset_id": "d:r:f", "file_key": "heights.tif", "record": {"title": "Heights"}}, tags)
        pm = record["profiler_metadata"]
        self.assertEqual((pm["raster"]["width"], pm["raster"]["epsg"], pm["geometry_type"]), (10, 4326, "raster"))
        self.assertEqual([round(v, 2) for v in pm["spatial_bbox"]], [-74.1, 40.85, -74.0, 40.9])
        self.assertIn("32-bit floating point", pm["attribute_keywords"])

    def test_scan_and_georeferenced_copy_indexed_once(self):
        entries = file_entries(invenio_record({"map_original.tif": 10, "map_georeferenced.tif": 10, "photo.TIF": 10}),
                               DOMAIN, max_file_bytes=1)
        self.assertEqual(sorted(e["file_key"] for e in entries), ["map_georeferenced.tif", "photo.TIF"])


class DocxCodebookTests(unittest.TestCase):
    def test_labels_from_a_word_codebook(self):
        from crawlers.invenio.codebook import is_documentation, value_labels
        body = ("<w:document><w:body><w:p><w:r><w:t>Variables</w:t></w:r></w:p>"
                "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>status</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:p><w:r><w:t>1 = Active, 2 = Closed &amp; archived</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
                "</w:body></w:document>")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", body)
        self.assertTrue(is_documentation("Codebook.docx"))
        found = value_labels([("Codebook.docx", buf.getvalue())], ["status"])
        self.assertEqual(found["status"]["labels"], {"1": "Active", "2": "Closed & archived"})


class KmlAndImageSetTests(unittest.TestCase):
    def test_kml_placemarks_and_extent(self):
        from crawlers.invenio.formats import read_kml
        path = Path(tempfile.mkdtemp()) / "sites.kml"
        path.write_text('<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
                        '<Placemark><name>Site A</name><ExtendedData><Data name="pop"><value>120</value></Data>'
                        '</ExtendedData><Point><coordinates>38.74,9.03,0</coordinates></Point></Placemark>'
                        '<Placemark><name>Site B</name><Point><coordinates>39.47,8.55</coordinates></Point></Placemark>'
                        '</Document></kml>')
        read = read_kml(path)
        self.assertEqual(read.header, ["name", "pop"])
        self.assertEqual(list(read.rows), [("Site A", "120"), ("Site B", "")])
        self.assertEqual((read.bbox, read.geometry_type), ([38.74, 8.55, 39.47, 9.03], "Point"))

    def test_zip_images_become_one_image_set(self):
        from unittest import mock

        from crawlers.invenio import crawler, transformer
        path = Path(tempfile.mkdtemp()) / "scans.zip"
        with zipfile.ZipFile(path, "w") as z:
            for k in range(30):
                z.writestr(f"stack/slice_{k}.tif", minimal_geotiff(lon=-74.1 + k * 0.01))
            z.writestr("stack/._slice_0.tif", b"resource fork")
        entry = {"dataset_id": "d:r:scans", "file_key": "scans.zip", "file_url": "x", "file_size": path.stat().st_size}

        @contextmanager_from_path(path)
        def fake_open(url, size): ...

        sets: list = []
        with mock.patch.object(crawler, "open_remote_zip", fake_open):
            crawler.expand_archive(entry, None, sets)
        self.assertEqual((len(sets), sets[0]["image_set"]["total"]), (1, 30))
        with mock.patch.object(transformer, "open_remote_zip", fake_open):
            record = transformer.profile_remote_image_set(sets[0])
        pm = record["profiler_metadata"]
        self.assertEqual((pm["raster"]["images"], pm["types"]), (30, ["raster"]))
        self.assertAlmostEqual(pm["spatial_bbox"][2], -74.1 + 29 * 0.01 + 0.1, places=6)  # union of the sampled tiles


def contextmanager_from_path(path):
    """A stand-in for open_remote_zip that opens a local zip."""
    from contextlib import contextmanager

    def wrap(_fn):
        @contextmanager
        def opener(url, size):
            with zipfile.ZipFile(path) as z:
                yield z
        return opener
    return wrap


class MergeImageSetTests(unittest.TestCase):
    def test_many_image_zips_in_a_record_are_one_set(self):
        from crawlers.invenio.crawler import merge_image_sets
        sets = [{"dataset_id": f"d:r:z{k}:images", "file_key": f"tile_{k}.zip (4 TIFF images)", "file_url": f"u{k}",
                 "file_size": 10, "image_set": {"total": 4, "samples": [f"t{k}/a.tif", f"t{k}/b.tif"]}} for k in range(6)]
        merged = merge_image_sets(sets)
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0]["dataset_id"], merged[0]["image_set"]["total"]), ("d:r:images", 24))
        self.assertEqual({s["zip"] for s in merged[0]["image_set"]["samples"]}, set(range(6)))  # spread over the zips
        self.assertEqual(len(merge_image_sets(sets[:2])), 2)


class CollectionTests(unittest.TestCase):
    """Zipped texts, MITgcm output, LAS point clouds, meshes, code (crawlers/invenio/collections.py)."""

    def test_readers(self):
        import struct
        from crawlers.invenio import collections as c
        meta = c.read_mitgcm_meta(io.BytesIO(b" nDims = [ 3 ];\n dimList = [\n 20, 1, 20,\n 100, 1, 100,\n 80, 1, 80\n ];\n"
                                             b" dataprec = [ 'float32' ];\n timeStepNumber = [ 565000 ];\n"), "neg/T.0000565000.meta")
        self.assertEqual((meta["variable"], meta["time_step"], meta["grid"]), ("T", 565000, "20 x 100 x 80"))
        text = c.read_text(io.BytesIO("AN GAOḊAL\nThe paper of the Irish language in America.\n".encode()), "p1.txt")
        self.assertEqual((text["script"], text["words"]), ("Gaelic script", 10))
        las = bytearray(375)
        las[:4] = b"LASF"; las[24], las[25] = 1, 2
        struct.pack_into("<HII", las, 94, 227, 227, 0)
        struct.pack_into("<I", las, 107, 455405)
        struct.pack_into("<6d", las, 179, 10.0, 1.0, 20.0, 2.0, 3.0, -1.0)
        row = c.read_las(io.BytesIO(bytes(las)), "t.las")
        self.assertEqual((row["points"], row["min_x"], row["max_y"], row["epsg"]), (455405, 1.0, 20.0, None))
        code = c.read_code(io.BytesIO(b"import pandas as pd\nfrom scipy import stats\ndf = pd.read_csv('data/deaths.csv')\n"), "a.py")
        self.assertEqual((code["libraries"], code["data_files_read"]), ("pandas, scipy", "deaths.csv"))

    def test_collection_jobs_from_a_zip(self):
        from crawlers.invenio.crawler import collection_jobs
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for k in range(25):
                z.writestr(f"ocr/page_{k}.txt", "text")
            z.writestr("README.txt", "x")
            for k in range(4):
                z.writestr(f"code/s{k}.py", "import os")
                z.writestr(f"code/.ipynb_checkpoints/s{k}-checkpoint.ipynb", "{}")
        with zipfile.ZipFile(buf) as z:
            jobs = collection_jobs({"dataset_id": "d:r:z", "file_key": "z.zip", "file_url": "u", "file_size": 1}, z)
        totals = {j["collection"]["kind"]: j["collection"]["total"] for j in jobs}
        self.assertEqual(totals, {"texts": 26, "code": 4})  # checkpoints skipped


class SpectralMatchTests(unittest.TestCase):
    def test_suggest_from_a_small_library(self):
        import math

        import numpy as np

        from crawlers.invenio import spectral_library as sl

        def band(xs, centers):
            return [sum(math.exp(-((x - c) / 12) ** 2) for c in centers) for x in xs]
        refs = {"PVC with plasticizer": [1720, 1255, 610], "polyethylene": [1450, 2920], "cellulose": [1600, 3300]}
        library = (np.vstack([sl.preprocess(sl.GRID, band(sl.GRID, c)) for c in refs.values()]), list(refs))
        xs = [400 + 2 * k for k in range(1801)]  # a sample on its own grid, peaks a little off
        matches = sl.suggest(xs, band(xs, [1722, 1256, 612]), library=library)
        self.assertEqual(matches[0][0], "PVC with plasticizer")
        self.assertEqual(sl.confidence(matches[0][1]), "confident")
        self.assertEqual(len(matches), 3)

    def test_too_little_overlap_gives_nothing(self):
        import numpy as np

        from crawlers.invenio import spectral_library as sl
        library = (np.zeros((1, len(sl.GRID))), ["x"])
        self.assertEqual(sl.suggest([700, 800, 900], [1, 2, 1], library=library), [])


class CompendiumTests(unittest.TestCase):
    def test_parts_roles_and_relations(self):
        from crawlers.invenio.compendium import build_compendium
        col = lambda name, label="": {"name": name, "semantic_type_label": label}  # noqa: E731
        docs = [
            {"id": "d:r:t1", "source_record": {"file_key": "data.zip/tracts.csv"},
             "profiler_metadata": {"columns": [col("GEOID", "US Census geographic identifier"), col("pop")], "nb_rows": 10}},
            {"id": "d:r:t2", "source_record": {"file_key": "data.zip/income.csv"},
             "profiler_metadata": {"columns": [col("geoid"), col("OBJECTID"), col("income")], "nb_rows": 10}},
            {"id": "d:r:t3", "source_record": {"file_key": "data.zip/other.csv"},
             "profiler_metadata": {"columns": [col("OBJECTID"), col("x")], "nb_rows": 5}},
            {"id": "d:r:z:code", "source_record": {"file_key": "code.zip (3 code files)"},
             "profiler_metadata": {"collection": {"kind": "code"}, "columns": []}},
        ]
        record = {"id": "r", "parent": {"id": "p"}, "metadata": {"title": "T", "related_identifiers": [
            {"identifier": "10.58153/abcde-12345", "scheme": "doi", "relation_type": {"id": "continues"}},
            {"identifier": "10.1038/x", "scheme": "doi", "relation_type": {"id": "issupplementto"},
             "resource_type": {"id": "publication-article"}}]},
            "files": {"entries": {"data.zip": {"size": 1}, "code.zip": {"size": 1}, "Report.pdf": {"size": 1}}}}
        code_rows = {"d:r:z:code": [{"file": "code/fit.py", "data_files_read": "tracts.csv, missing.csv"}]}
        c = build_compendium(record, docs, "d", code_rows, {"abcde-12345"})
        roles = {p["file_key"]: p["role"] for p in c["parts"]}
        self.assertEqual(roles["Report.pdf"], "documentation")
        self.assertNotIn("data.zip", roles)  # covered by its indexed members
        self.assertEqual(roles["code.zip (3 code files)"], "code")
        keys = c["relations"]["join_keys"]
        self.assertEqual([(k["column"], len(k["datasets"])) for k in keys], [("GEOID", 2)])  # OBJECTID is no key
        reads = {r["reads"]: r["part"] for r in c["relations"]["code_reads"]}
        self.assertEqual(reads, {"tracts.csv": "d:r:t1", "missing.csv": None})
        self.assertEqual(c["relations"]["related_records"],
                         [{"record_id": "abcde-12345", "relation": "continues", "relation_words": "continues", "indexed": True}])
        self.assertIn("3 tables", c["summary"])
        self.assertEqual(len(c["relations"]["publications"]), 1)
