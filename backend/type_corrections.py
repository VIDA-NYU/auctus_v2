"""Column-level changes for one audited run. No changes to stored runs or profiles."""
import json
from pathlib import Path

PATCH = json.loads(Path(__file__).with_name("type_corrections.json").read_text())
TYPES = "stratyper_types"


class Drift(ValueError):
    """The audited labels or schema no longer match."""


def correct(document, *, reverse=False):
    """Validate every target before changing any column in a dataset."""
    edits = PATCH["datasets"].get(document["id"])
    if not edits:
        return False
    if document.get("stratyper_run") != PATCH["run_id"]:
        raise Drift("different StraTyper run")
    columns = (document.get("profiler_metadata") or {}).get("columns") or []
    pending = []
    for name, edit in edits.items():
        matches = [c for c in columns if c.get("name") == name]
        if len(matches) != 1:
            raise Drift(f"missing or ambiguous column {name}")
        col = matches[0]
        before, after = edit["before"], edit["after"]
        if reverse:
            before, after = after, before
        if col.get(TYPES) == after:
            continue
        if col.get(TYPES) != before or not after:
            raise Drift(f"unexpected labels for {name}")
        pending.append((col, after))
    if not pending:
        return False
    for col, after in pending:
        col[TYPES] = list(after)
    document[TYPES] = sorted({t for c in columns for t in c.get(TYPES, [])})
    return True
