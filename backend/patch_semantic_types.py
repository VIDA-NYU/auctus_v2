"""Preview, apply or roll back the reviewed label edits. See SEMANTIC_TYPES.md."""
import argparse
import json
from pathlib import Path

from type_corrections import PATCH, TYPES, Drift, correct


def version(hit):
    return [hit["_seq_no"], hit["_primary_term"]]


def inspect_doc(client, index, key):
    hit = client.get(index=index, id=key)
    if hit["_source"].get("id") != key or hit["_index"] != index:
        raise Drift(f"unexpected document or index for {key}")
    doc = hit["_source"]
    columns = (doc.get("profiler_metadata") or {}).get("columns") or []
    if doc.get(TYPES) != sorted({t for c in columns for t in c.get(TYPES, [])}):
        raise Drift(f"{key}: dataset labels differ from column union")
    return hit


def index_uuid(client, index):
    return client.indices.get_settings(index=index)[index]["settings"]["index"]["uuid"]


def preview(client, index):
    uuid = index_uuid(client, index)
    changes = {}
    for key, edits in PATCH["datasets"].items():
        hit = inspect_doc(client, index, key)
        doc = hit["_source"]
        try:
            touched = [c for c in (doc.get("profiler_metadata") or {}).get("columns", [])
                       if c.get("name") in edits]
            pristine = all(c.get(TYPES) == edits[c["name"]]["before"] for c in touched)
            if correct(doc):
                # A partial initial state would make the inverse patch ambiguous.
                if not pristine:
                    raise Drift("partially applied edits")
                changes[key] = {"version": version(hit), "edits": edits}
        except Drift as exc:
            raise Drift(f"{key}: {exc}") from exc
    return {"index": index, "uuid": uuid, "run": PATCH["run_id"], "changes": changes}


def execute(client, index, plan, log, *, reverse=False):
    if plan["index"] != index or plan["run"] != PATCH["run_id"] or plan["uuid"] != index_uuid(client, index):
        raise Drift("wrong index or run")
    for key, entry in plan["changes"].items():
        if key not in PATCH["datasets"] or entry["edits"] != PATCH["datasets"][key]:
            raise Drift(f"{key}: patch changed")
        hit = inspect_doc(client, index, key)
        doc = hit["_source"]
        if not correct(doc, reverse=reverse):
            continue
        if version(hit) != entry["version"]:
            raise Drift(f"{key}: changed since preview")
        result = client.update(
            index=index, id=key,
            params={"if_seq_no": hit["_seq_no"], "if_primary_term": hit["_primary_term"]},
            body={"doc": {TYPES: doc[TYPES], "profiler_metadata": {"columns": doc["profiler_metadata"]["columns"]}}},
        )
        log.write(json.dumps({"index": index, "uuid": plan["uuid"], "run": plan["run"], "id": key,
                              "version": version(result), "edits": entry["edits"]}) + "\n")
        log.flush()
    client.indices.refresh(index=index)


def rollback_plan(path, index):
    uuid = None
    changes = {}
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if uuid is None:
            uuid = record["uuid"]
        if record["uuid"] != uuid or record["index"] != index or record["run"] != PATCH["run_id"]:
            raise Drift("wrong receipt")
        changes[record["id"]] = record
    return {"index": index, "uuid": uuid, "run": PATCH["run_id"], "changes": changes}


def main():
    from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preview", "apply", "rollback"])
    parser.add_argument("input_or_plan", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    index, client = AUCTUS_INDEX_NAME, get_client()
    path = args.input_or_plan
    if args.action == "preview":
        plan = preview(client, index)
        with path.open("x") as f:
            json.dump(plan, f, indent=2)
        print(f"{len(plan['changes'])} documents would change in {index}")
        return
    if not args.receipt:
        parser.error("a new --receipt path is required")
    reverse = args.action == "rollback"
    plan = rollback_plan(path, index) if reverse else json.loads(path.read_text())
    with args.receipt.open("x") as log:
        execute(client, index, plan, log, reverse=reverse)


if __name__ == "__main__":
    main()
