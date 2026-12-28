# Semantic type aliases and reviewed corrections

## Search and display

Each array in `type_aliases.json` contains existing StraTyper names. The first is the display name. The December 24 NYC catalog uses the name with the greatest dataset coverage, breaking ties alphabetically. Four groups prefer the existing representation-neutral label (Binary Indicator, Marital Status, Trip Purpose and Fuel Type). Codes and text remain distinct raw values.

The alias list applies to all searches served by this build. The API expands semantic filters to the full group and counts distinct matching documents with a filters aggregation. It returns the alternate-to-display map in `aggregations.semantic_types_count.aliases`. Results and dataset details collapse equivalent labels in memory. This requires no alias migration or changes to stored runs. To revert aliases, restore the previous application version.

## Optional corrections

The patch in `type_corrections.json` is specific to the NYC run `20261222T160446Z`. It has no automatic effect by default. It lists the exact reviewed before and after arrays for 95 columns, 69 of them `bin` columns that were labeled BBL Tax Lot Number. Other tags on those columns may still need review. The worker and run application code use the same patch only when `AUCTUS_TYPE_CORRECTIONS=1` and the run matches. An image change alone does not correct existing documents.

From the backend directory, check the configured OpenSearch host and concrete index first. Run the preview without enabling worker corrections. Use a new path for each output. Inspect the plan against the approved changes before writing.

```sh
python3 patch_semantic_types.py preview plan.json
```

With release approval, schedule a quiet window without ingestion, reindexing, index switches or other type jobs. Keep the plan and receipts outside the repository on persistent storage. Apply to the same index and verify a second preview has no pending changes. Enable the worker setting for future reindexing of this run only after verifying the index.

```sh
python3 patch_semantic_types.py apply plan.json --receipt applied.jsonl
python3 patch_semantic_types.py preview check.json
```

Each write checks the document version. The operation is not transactional across documents. If a conflict or timeout interrupts the run, stop, inspect the affected documents and compare the receipt with the original plan. A write with a lost response may require manual reconciliation. Never force a stale plan onto newer documents. Preserve all receipts across attempts.

For rollback, disable the worker setting, keep other writers paused, and use the receipt from each apply in reverse chronological order. The rollback checks the index UUID, run, labels and document versions. Verify the restored fields against the original plan before resuming ingestion.

```sh
python3 patch_semantic_types.py rollback applied.jsonl --receipt reverted.jsonl
```

## Tests

Run `python3 -m pytest -q tests` from backend and `node --test tests/*.js` and `npm run build` from frontend. The opt-in snapshot test needs a disposable local OpenSearch 2.13 node on 127.0.0.1 port 19237 and `AUDIT_LABELS` set to a local JSON file keyed by dataset ID. Use the December 24 snapshot containing only id, column_count, stratyper_run, stratyper_types and profiler_metadata.columns with name and stratyper_types. The test creates and removes a unique test index. Do not point the port at a shared cluster.
