"""Resolve equivalent filter labels without rewriting the stored annotations."""
import json
from pathlib import Path


def alias_index(groups):
    """First member is the display label. Reject ambiguous or chained groups."""
    index = {}
    for group in groups:
        if not isinstance(group, list) or len(group) < 2:
            raise ValueError(f"Invalid alias group: {group}")
        for label in group:
            if not isinstance(label, str) or not label.strip() or label in index:
                raise ValueError(f"Invalid or repeated semantic type: {label}")
            index[label] = group
    return index


GROUPS = json.loads(Path(__file__).with_name("type_aliases.json").read_text())
BY_NAME = alias_index(GROUPS)
ALIASES = {name: group[0] for name, group in BY_NAME.items() if name != group[0]}


def expand(labels):
    return sorted({name for label in labels if label for name in BY_NAME.get(label, [label])})


def canonicalize(record):
    if record.get("stratyper_types"):
        record["stratyper_types"] = sorted({ALIASES.get(t, t) for t in record["stratyper_types"]})


# A document can carry several members. One filters bucket per group counts it once.
FACETS = {
    "semantic_types_count": {"terms": {"field": "stratyper_types", "size": 5000, "exclude": list(BY_NAME)}},
    "semantic_groups": {"filters": {"filters": {
        group[0]: {"terms": {"stratyper_types": group}} for group in GROUPS
    }}},
}


def merge_facets(aggregations):
    groups = aggregations.pop("semantic_groups", {}).get("buckets", {})
    facet = aggregations.get("semantic_types_count")
    if facet is not None:
        buckets = facet["buckets"]
        buckets.extend({"key": key, "doc_count": bucket["doc_count"]}
                       for key, bucket in groups.items() if bucket["doc_count"])
        buckets.sort(key=lambda b: (-b["doc_count"], b["key"]))
        facet["aliases"] = ALIASES
