# Providers

A **provider** is a data-portal platform, such as Socrata or CKAN. One provider
serves many portals: the Socrata provider handles `data.cityofnewyork.us`,
`data.cityofchicago.org`, `health.data.ny.gov`, and so on.

Everything specific to a platform lives in one file in `backend/providers/`.
The rest of the code never checks provider names. It looks the provider up by
the name stored in each record and asks it.

```text
backend/providers/
  __init__.py    registry (PROVIDERS), get_provider(), add_dataset_links()
  base.py        Provider: the template every provider follows
  socrata.py     SocrataProvider
  ckan.py        CkanProvider (links only; discovery not implemented yet)
```

---

## The template

`providers/base.py` defines `Provider`. A provider sets two attributes and
overrides the methods its platform supports. Methods it doesn't override return
nothing, so a new provider can start with links only and grow.

| Member | Used for |
|---|---|
| `name` | Key in `config.json` (`active_providers`, `providers`) and the value stored in each record's `provider` field, e.g. `socrata` |
| `label` | Human-readable platform name, e.g. `Socrata` |
| `discover(domain, limit)` | Dataset IDs on one portal. The ingest driver calls it for each portal. |
| `landing_page_url(domain, dataset_id)` | The dataset's page on its portal, for people to open |
| `download_url(domain, dataset_id)` | A URL that downloads the full dataset |
| `row_count(domain, dataset_id)` | Number of rows in the full dataset, used to show its [size](#dataset-size) |
| `estimated_size_bytes(domain, dataset_id)` | Rough size of the full download, used by full-dataset runs to queue the smallest first and by `--max-size-gb`. Socrata: rows × columns × 14 bytes. |

For Socrata:

| | URL |
|---|---|
| Landing page | `https://<domain>/d/<id>`, Socrata's permanent short link to the dataset page |
| Download | `https://<domain>/api/v3/views/<id>/export.csv` |
| Row count | `https://<domain>/resource/<id>.json?$select=count(*)` |

---

## Dataset links

Every record has two links, shown in the dataset details on the site:

| Field | Meaning |
|---|---|
| `landing_page_url` | The dataset's page on its portal ("View on …") |
| `download_url` | The full dataset as a file ("Download CSV") |

The worker stores both in the MinIO profile and the search document. A link the
portal gives in its own metadata is kept; otherwise the provider builds it from
the record's `provider`, `domain` and `id` (`add_dataset_links()`).

Records stored before `landing_page_url` existed get it the same way when they
are returned by the search API. So do profiles published as a
[catalog version](catalog-versions.md) without it. Nothing needs to be
re-ingested.

## Dataset size

Each record has `row_count`, `column_count`, `size_bytes` and `size_estimated`,
shown next to the title in the results and in the dataset details.

Portals rarely give a file size (Socrata doesn't, and its CSV export is
streamed without a length), and downloading every full dataset to measure it
would be too expensive. So by default the size is **estimated**: the profiling sample's
bytes per row times the portal's row count, shown with a `~`. When the whole
dataset fits in the sample, or was downloaded in full (`--full-dataset`), the
size is exact. In tests the estimate was
within about 5–35% of the real CSV size, usually on the low side. The logic is
in `backend/dataset_size.py`.

---

## Adding a provider

1. Create `backend/providers/<name>.py` with a subclass of `Provider`:

    ```python
    from providers.base import Provider


    class ExampleProvider(Provider):
        name = "example"
        label = "Example"

        async def discover(self, domain: str, limit: int) -> list[str]:
            ...  # call the platform's catalog API, return dataset IDs

        def landing_page_url(self, domain: str, dataset_id: str) -> str | None:
            return f"https://{domain}/datasets/{dataset_id}"

        def download_url(self, domain: str, dataset_id: str) -> str | None:
            return f"https://{domain}/datasets/{dataset_id}/download.csv"
    ```

    Anything else specific to the platform (API clients, URL formats, parsing)
    belongs in this file or in a `crawlers/<name>/` package it imports.

2. Register an instance in `PROVIDERS` in `backend/providers/__init__.py`.
3. Add the name to `active_providers` in `backend/config/config.json`, with its
   portals under `providers.<name>` (see [Configuration](configuration.md#ingestion-pipeline-files)).

!!! note
    Fetching a dataset's metadata and sample is still Socrata-specific
    (`crawlers/socrata/transformer.py`). Moving those steps into the provider
    template is the next step before a second provider can be fully ingested.
