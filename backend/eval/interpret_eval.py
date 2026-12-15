"""Score how well an LLM understands natural-language search queries.

Runs 25 test queries through the query interpreter (api/interpret.py) and
compares each answer with the expected topic, place, dates, data types and
source, both as the model answered and after the interpreter's checks. Use it
to compare models or to check a change to the instructions (SYSTEM_PROMPT).

Run from backend/ (the place lookup is not called; places are compared by name):

    # The configured chain: Portkey, then the backup LLM if Portkey fails
    python3 eval/interpret_eval.py

    # Only the backup LLM, e.g. a model on the local Ollama
    python3 eval/interpret_eval.py --backup-only \\
        --url http://localhost:11434/v1 --model qwen2.5:7b

In Docker, use --url http://host.docker.internal:11434/v1 to reach the host's
Ollama. Results on 2026-12-14, queries fully right after the checks (as
answered): qwen2.5:7b 25/25 (19/25), 1.2 s per query on an M-series Mac;
llama3.2-vision:11b 21/25 (16/25), 1.8 s. The checks and instructions were
tuned on these queries, so new queries will score lower: add real ones.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import api.interpret as interpret  # noqa: E402

NYC, CHICAGO, NY_HEALTH = "data.cityofnewyork.us", "data.cityofchicago.org", "health.data.ny.gov"
# Fixed, so results don't depend on what is indexed. Names as the portals give them.
SOURCES = [
    (NYC, "NYC Open Data"),
    (CHICAGO, "City of Chicago | Data Portal"),
    (NY_HEALTH, "State of New York | Open Data"),
]

LAST_YEAR = date.today().year - 1

# query, expected: a word of the topic ("" for no topic), place (part of its
# name) or None, temporal_start, temporal_end, types, source
CASES = [
    ("taxi trips in Brooklyn since 2020 with pickup coordinates", "taxi", "brooklyn", "2020-01-01", None, ["spatial"], []),
    ("city employee salaries from the Chicago data portal", "salar", None, None, None, [], [CHICAGO]),
    ("restaurant inspection results in Queens during 2019", "restaurant", "queens", "2019-01-01", "2019-12-31", [], []),
    ("I need data about covid hospitalizations by county over time", "covid", None, None, None, ["temporal"], []),
    ("building permits issued before 2015 with addresses", "permit", None, None, "2014-12-31", ["spatial"], []),
    ("datasets in Brooklyn with addresses", "", "brooklyn", None, None, ["spatial"], []),
    ("rat sightings in Manhattan", "rat", "manhattan", None, None, [], []),
    ("air quality measurements in the Bronx between 2015 and 2018", "air", "bronx", "2015-01-01", "2018-12-31", [], []),
    ("school attendance by district", "attendance", None, None, None, [], []),
    ("crime reports in Chicago with coordinates", "crime", "chicago", None, None, ["spatial"], []),
    ("NYC Open Data about street trees", "tree", None, None, None, [], [NYC]),
    ("911 calls after 2021", "911", None, "2022-01-01", None, [], []),
    ("noise complaints in Queens last year", "noise", "queens", f"{LAST_YEAR}-01-01", f"{LAST_YEAR}-12-31", [], []),
    ("medicaid providers in New York State", "medicaid", "new york", None, None, [], []),
    ("map of bike lanes in Manhattan", "bike", "manhattan", None, None, ["spatial"], []),
    ("hospital beds statistics by state", "hospital", None, None, None, ["numerical"], []),
    ("subway ridership monthly since 2019", "subway", None, "2019-01-01", None, ["temporal"], []),
    ("housing violations in Harlem from 2010 to 2012", "housing", "harlem", "2010-01-01", "2012-12-31", [], []),
    ("job filings from the Department of Buildings", "job", None, None, None, [], []),
    ("show me datasets about vaccination rates for children", "vaccin", None, None, None, [], []),
    ("parking tickets issued in 2023 with locations", "parking", None, "2023-01-01", "2023-12-31", ["spatial"], []),
    ("COVID testing data from the New York State health portal", "covid", None, None, None, [], [NY_HEALTH]),
    ("traffic crashes near Times Square", "crash", "times square", None, None, [], []),
    ("What datasets have information on homeless shelters in New York City?", "homeless", "new york", None, None, [], []),
    ("graffiti cleanup requests with dates and categories", "graffiti", None, None, None, ["temporal", "categorical"], []),
]
FIELDS = ("topic", "place", "dates", "types", "source")


def check(case, topic, place, start, end, types, source) -> dict[str, bool]:
    _, want_topic, want_place, want_start, want_end, want_types, want_source = case
    return {
        "topic": topic == "" if want_topic == "" else want_topic in (topic or "").lower(),
        "place": place is None if want_place is None else want_place in (place or "").lower(),
        "dates": (start, end) == (want_start, want_end),
        "types": sorted(types) == sorted(want_types),
        "source": sorted(source) == sorted(want_source),
    }


def _list(value) -> list[str]:
    return [str(v).lower() for v in value] if isinstance(value, list) else []


def _text(value) -> str | None:
    return value if isinstance(value, str) else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backup-only", action="store_true", help="skip Portkey and use only the backup LLM")
    parser.add_argument("--url", help="backup LLM server (default: QUERY_FALLBACK_URL)")
    parser.add_argument("--model", help="backup LLM model (default: QUERY_FALLBACK_MODEL)")
    args = parser.parse_args()
    if args.url:
        interpret.QUERY_FALLBACK_URL = args.url.rstrip("/")
    if args.model:
        interpret.QUERY_FALLBACK_MODEL = args.model
    if args.backup_only:
        if not interpret.QUERY_FALLBACK_URL:
            parser.error("--backup-only needs --url or QUERY_FALLBACK_URL")
        interpret._get_portkey_client = lambda: None
    domains = [domain for domain, _ in SOURCES]

    totals = {"model": dict.fromkeys(FIELDS, 0), "checked": dict.fromkeys(FIELDS, 0)}
    fully_right = {"model": 0, "checked": 0}
    wrong, seconds = [], []
    for case in CASES:
        query = case[0]
        started = time.monotonic()
        raw = interpret._call_llm(query, SOURCES)
        seconds.append(time.monotonic() - started)
        if raw is None:
            sys.exit("No LLM configured: set PORTKEY_API_KEY or QUERY_FALLBACK_URL (or use --url).")
        answer = interpret._parse_json(raw) or {}

        as_answered = check(
            case, _text(answer.get("topic")), _text(answer.get("place")),
            interpret._iso_date(answer.get("temporal_start")), interpret._iso_date(answer.get("temporal_end")),
            _list(answer.get("types")), _list(answer.get("source")),
        )
        cleaned = interpret._clean(answer, query, domains)
        filters = cleaned["filters"]
        checked = check(
            case, cleaned["topic"], cleaned["place_name"], filters.get("temporal_start"),
            filters.get("temporal_end"), filters.get("types", []), filters.get("source", []),
        )
        for name, result in (("model", as_answered), ("checked", checked)):
            for field, ok in result.items():
                totals[name][field] += ok
            fully_right[name] += all(result.values())
        if not all(checked.values()):
            wrong.append(
                f"  {query!r}: {', '.join(f for f, ok in checked.items() if not ok)} wrong -> "
                f"topic={cleaned['topic']!r} place={cleaned['place_name']!r} filters={filters}"
            )

    n = len(CASES)
    model = "chain (Portkey, then backup)" if not args.backup_only else interpret.QUERY_FALLBACK_MODEL
    print(f"{model}: {sum(seconds) / n:.1f} s per query (first call includes loading a local model)")
    for name, label in (("model", "as answered"), ("checked", "after checks")):
        fields = "  ".join(f"{f} {totals[name][f]}/{n}" for f in FIELDS)
        print(f"  {label:13} fully right {fully_right[name]}/{n}  |  {fields}")
    print("Wrong after checks:" if wrong else "All right after checks.")
    print("\n".join(wrong))


if __name__ == "__main__":
    main()
