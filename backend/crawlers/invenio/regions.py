"""Table regions: a sheet's raw cells (no header assumed) -> sheet kind + tables. No I/O, no LLM.

Repository spreadsheets and CSVs are rarely one table with its header in row 1: titles and notes sit
above the header, units under it, tables side by side or stacked, figure panels repeat the same
columns, a ReadMe sheet comes first. Read as one table from row 1, the header became a data row and
the columns came out Unnamed / _duplicated_ (52 CaltechDATA and 6 UltraViolet files, 2026-11-27).

  1. blocks: XY-cut of the occupied cells on empty bands (2+ empty rows, or an empty column)
  2. block kind: text (titles, notes: they become captions) / table / small
  3. header: scored on each block's first rows (text over numeric columns; filled, unique names);
     the name row is the header row with the most cells, rows under it are units, rows over it
     group names; an all-text block falls back to the density rule (b0b8d42)
  4. datasets (Cedric, 2026-11-27): blocks with the same column names are one dataset with parts
     (figure panels); the biggest table or group is the sheet's main dataset; other tables under
     3 rows or 2 columns are skipped and counted

Checked on 158 hand-labelled files (output/table-regions, 30% held out): header right on 82% of
the problem sheets vs 2% read from row 1, 96% of control sheets vs 30%.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NUM = re.compile(r"^[-+−]?(\d[\d,]*\.?\d*|\.\d+)([eE][-+]?\d+)?%?$")
NA = {"", "na", "n/a", "nan", "null", "none", "-", "--", "nd", "n.d.", "#n/a", "#value!", "#div/0!", "inf", "-inf"}
DOC_NAMES = re.compile(r"read\s*_?me|^notes?$|codebook|code book|dictionary|^about|description|^info|legend"
                       r"|metadata|^key$|^variables?$|instructions|^contents?$|abbreviation|^documentation", re.I)
# a file named as documentation: every sheet in it is documentation (codebooks laid out as tables)
DOC_FILES = re.compile(r"codebook|code_book|data.?dictionary|file.?layout|read.?me", re.I)
DATASET_MIN_ROWS = 20
HEADER_CANDIDATES = 6


def filled(c: str) -> bool:
    return bool(c and c.strip())


def is_num(c: str) -> bool:
    s = c.strip().replace(" ", "")
    return bool(NUM.match(s)) or s.lower() in ("nan", "inf", "-inf")


def is_na(c: str) -> bool:
    return c.strip().lower() in NA


@dataclass
class Block:
    r0: int
    r1: int
    c0: int
    c1: int
    kind: str = ""
    header_rows: list[int] = field(default_factory=list)
    caption_rows: list[int] = field(default_factory=list)
    start: int = 0  # first row of the table proper (the header, or the first data row)
    col_list: list[int] | None = None  # the block's columns when empty ones between are dropped


class Grid:
    def __init__(self, rows: list[list[str]]):
        width = max((len(r) for r in rows), default=0)
        self.rows = [[("" if v is None else str(v)) for v in r] + [""] * (width - len(r)) for r in rows]
        self.h, self.w = len(self.rows), width

    def f(self, r: int, c: int) -> bool:
        return filled(self.rows[r][c])

    def row_cells(self, r: int, c0: int, c1: int) -> list[int]:
        return [c for c in range(c0, c1 + 1) if self.f(r, c)]


# ---------------------------------------------------------------- 2. XY-cut

def _trim(g: Grid, r0, r1, c0, c1):
    rows = [r for r in range(r0, r1 + 1) if g.row_cells(r, c0, c1)]
    if not rows:
        return None
    cols = [c for c in range(c0, c1 + 1) if any(g.f(r, c) for r in rows)]
    return rows[0], rows[-1], cols[0], cols[-1]


def _row_cuts(g: Grid, r0, r1, c0, c1):
    """Split points between rows: 2+ empty rows, or one empty row followed by a lone title cell
    (a section caption) over a wider row."""
    empty = [not g.row_cells(r, c0, c1) for r in range(r0, r1 + 1)]
    width = c1 - c0 + 1
    pieces, start, r = [], r0, r0
    while r <= r1:
        if empty[r - r0]:
            e = r
            while e <= r1 and empty[e - r0]:
                e += 1
            run = e - r
            cut = run >= 2
            if run == 1 and width >= 2 and e + 1 <= r1:
                nxt = g.row_cells(e, c0, c1)
                after = g.row_cells(e + 1, c0, c1)
                above = [q for q in range(start, r) if len(g.row_cells(q, c0, c1)) >= 2]
                cut = (len(nxt) == 1 and len(after) >= 2
                       and (_texty(g, e + 1, after) or _repeats(g, e + 1, range(start, r), c0, c1)
                            # a lone title over a wide row, below a piece that is already a table
                            or (len(above) >= 2 and len(after) >= 0.6 * max(len(g.row_cells(q, c0, c1)) for q in above))))
                # or a new header straight after the blank row: text cells over a row with numbers,
                # below a piece that had numbers too
                cut = cut or (len(nxt) >= 2 and _texty(g, e, nxt)
                              and any(is_num(g.rows[e + 1][c]) for c in after)
                              and any(is_num(v) for q in range(start, r) for v in g.rows[q][c0:c1 + 1]))
            if cut and r > start:
                pieces.append((start, r - 1))
                start = e
            r = e
        else:
            r += 1
    pieces.append((start, r1))
    return pieces


def _digit_heavy(c: str) -> bool:
    s = c.strip()
    return bool(s) and sum(ch.isdigit() for ch in s) > 0.5 * len(s)


def _texty(g: Grid, r, cells) -> bool:
    """A header-looking row: at most 10% of its cells are numbers."""
    return sum(is_num(g.rows[r][c]) for c in cells) <= 0.1 * len(cells)


def _names(g: Grid, r, c0, c1):
    return [g.rows[r][c].strip().casefold() for c in range(c0, c1 + 1) if g.f(r, c)]


def _repeats(g: Grid, r, rows, c0, c1) -> bool:
    """Row r repeats an earlier row's cells (a header printed again for the next table)."""
    mine = _names(g, r, c0, c1)
    for q in list(rows)[:8]:
        other = _names(g, q, c0, c1)
        if mine and other and len(set(mine) & set(other)) >= 0.6 * max(len(set(mine)), len(set(other))):
            return True
    return False


def caption_like(g: Grid, r, c0, c1) -> bool:
    """A title or note line: one cell over a wide block, or a sentence in a mostly empty row."""
    cells = g.row_cells(r, c0, c1)
    width = c1 - c0 + 1
    if not cells or any(is_num(g.rows[r][c]) for c in cells):
        return False
    if len(cells) == 1 and width >= 3:
        return True
    return len(cells) <= max(1, width // 2) and any(len(g.rows[r][c].strip()) > 30 and " " in g.rows[r][c].strip()
                                                    for c in cells)


def _col_cuts(g: Grid, r0, r1, c0, c1):
    """Split at columns that are empty in every row that isn't a sparse title row."""
    widths = {r: len(g.row_cells(r, c0, c1)) for r in range(r0, r1 + 1)}
    width = c1 - c0 + 1
    sparse_max = 1 if width < 6 else 2
    solid = [r for r, w in widths.items() if w > sparse_max and not caption_like(g, r, c0, c1)]
    if len(solid) < 2:
        return [(c0, c1)]
    empty = [c for c in range(c0, c1 + 1) if not any(g.f(r, c) for r in solid)]
    pieces, start = [], c0
    for c in empty:
        if c > start:
            pieces.append((start, c - 1))
        start = c + 1
    if start <= c1:
        pieces.append((start, c1))
    pieces = pieces or [(c0, c1)]
    # merge back across spacer columns that are empty in every row (titles included) when both
    # sides fill the same rows: one table with a blank column, not two tables side by side
    merged = [pieces[0]]
    for a, z in pieces[1:]:
        pa, pz = merged[-1]
        gap = range(pz + 1, a)
        spacer = all(not g.f(r, c) for c in gap for r in range(r0, r1 + 1))
        left = {r for r in range(r0, r1 + 1) if g.row_cells(r, pa, pz)}
        right = {r for r in range(r0, r1 + 1) if g.row_cells(r, a, z)}
        same = left and right and min(left) == min(right) and len(left & right) >= 0.9 * len(left | right)
        # the same column names on both sides (in the first rows) = two tables printed side by side
        heads = sorted(left)[:4] if left else []
        repeated = same and any(len(set(_names(g, q, pa, pz)) & set(_names(g, q, a, z))) >= 2 for q in heads)
        if spacer and same and len(gap) == 1 and not repeated:
            merged[-1] = (pa, z)
        else:
            merged.append((a, z))
    return merged


def xy_cut(g: Grid, r0, r1, c0, c1, depth=0) -> list[Block]:
    box = _trim(g, r0, r1, c0, c1)
    if box is None:
        return []
    r0, r1, c0, c1 = box
    if depth > 12:
        return [Block(r0, r1, c0, c1)]
    rows = _row_cuts(g, r0, r1, c0, c1)
    if len(rows) > 1:
        return [b for a, z in rows for b in xy_cut(g, a, z, c0, c1, depth + 1)]
    cols = _col_cuts(g, r0, r1, c0, c1)
    if len(cols) > 1:
        return [b for a, z in cols for b in xy_cut(g, r0, r1, a, z, depth + 1)]
    return [Block(r0, r1, c0, c1)]


# ---------------------------------------------------------------- 3. block kind

def _block_kind(g: Grid, b: Block) -> str:
    cells = [g.rows[r][c] for r in range(b.r0, b.r1 + 1) for c in range(b.c0, b.c1 + 1) if g.f(r, c)]
    nrows = b.r1 - b.r0 + 1
    ncols = b.c1 - b.c0 + 1
    if len(cells) <= 2:
        return "text"
    numeric = sum(is_num(c) for c in cells) / len(cells)
    longtext = sum(len(c) > 40 and " " in c.strip() for c in cells) / len(cells)
    if ncols == 1 and numeric < 0.5 and (longtext > 0.3 or nrows <= 2):
        return "text"
    if ncols <= 2 and longtext > 0.5:
        return "text"
    if nrows >= 3:
        return "table"
    return "small"


# ---------------------------------------------------------------- 4. header

def _col_types(g: Grid, rows: list[int], c0, c1):
    """Per column: 'num' if most filled non-NA cells are numbers, 'text' if most aren't, None if empty."""
    out = {}
    for c in range(c0, c1 + 1):
        vals = [g.rows[r][c] for r in rows if g.f(r, c) and not is_na(g.rows[r][c])]
        if not vals:
            out[c] = None
            continue
        frac = sum(is_num(v) for v in vals) / len(vals)
        out[c] = "num" if frac >= 0.8 else "text" if frac <= 0.2 else "mixed"
    return out


def _data_like(g: Grid, r: int, types, c0, c1) -> float | None:
    """How much row r looks like the data below it: share of its cells in numeric columns that are
    numeric (or NA). None when the row has no cells in numeric columns (nothing to contrast)."""
    cells = [c for c in g.row_cells(r, c0, c1) if types.get(c) == "num"]
    if not cells:
        return None
    return sum(is_num(g.rows[r][c]) or is_na(g.rows[r][c]) for c in cells) / len(cells)


def _typical_width(g: Grid, rows, c0, c1):
    ws = [len(g.row_cells(r, c0, c1)) for r in rows]
    ws = [w for w in ws if w >= 1]
    if not ws:
        return 0
    return max(set(ws), key=lambda w: (ws.count(w), w))


def _density_header(g: Grid, b: Block) -> int:
    """The b0b8d42 rule, inside a block: first row filling 75% of the typical width, or the row above
    it when that one is a cell short."""
    rows = list(range(b.r0, min(b.r1, b.r0 + 50) + 1))
    widths = [len(g.row_cells(r, b.c0, b.c1)) for r in rows]
    multi = [w for w in widths if w >= 2]
    if not multi:
        return b.r0
    typical = max(set(multi), key=lambda w: (multi.count(w), w))
    dense = max(2, -(-3 * typical // 4))
    first = next((i for i, w in enumerate(widths) if w >= dense), 0)
    if first > 0 and widths[first - 1] >= max(2, typical - 1):
        first -= 1
    return rows[first]


def _header(g: Grid, b: Block):
    """(header_rows, start_row). Scores the block's first rows; rows above the header are captions."""
    ncols = b.c1 - b.c0 + 1
    last_cand = min(b.r1, b.r0 + HEADER_CANDIDATES - 1)
    body = list(range(min(b.r1, last_cand + 1), min(b.r1, b.r0 + 60) + 1))
    types = _col_types(g, body, b.c0, b.c1) if body else {}
    has_num = any(t == "num" for t in types.values())
    typical = _typical_width(g, body or [b.r0], b.c0, b.c1)
    need = max(1, min(typical - 1, int(0.6 * typical + 0.999))) if typical else 1

    if not has_num:
        # all-text table: no type contrast to score, fall back to the density rule (after any
        # title / note lines at the top)
        top = b.r0
        while top < b.r1 and caption_like(g, top, b.c0, b.c1):
            top += 1
        h = _density_header(g, Block(top, b.r1, b.c0, b.c1))
        if ncols == 1:
            return [], b.r0  # a lone text column: a list, no header to find
        return [h], h

    # matrix with a blank corner: first row empty in the first column only, rows below keyed there
    first_cells = g.row_cells(b.r0, b.c0, b.c1)
    if (ncols >= 3 and not g.f(b.r0, b.c0) and len(first_cells) == ncols - 1
            and all(g.f(r, b.c0) for r in body[:20] if g.row_cells(r, b.c0, b.c1))):
        return [b.r0], b.r0
    # walk down: the header is the first wide-enough row that doesn't look like data, or, when data
    # starts first, the last text row right above it (a short header: "Time | PBS" over replicates)
    header, pending = None, None
    for r in range(b.r0, last_cand + 1):
        cells = g.row_cells(r, b.c0, b.c1)
        if not cells or caption_like(g, r, b.c0, b.c1):
            continue
        dl = _data_like(g, r, types, b.c0, b.c1)
        if dl is not None and dl >= 0.7:
            header = pending
            break
        if len(cells) >= need or (len(cells) >= 2 and len(cells) >= typical - 1):
            header = r
            break
        if len(cells) >= 2 and (dl is None or dl < 0.3):
            pending = r
    if header is None:
        # first data row: everything above it is caption
        first_data = next((r for r in range(b.r0, b.r1 + 1)
                           if (_data_like(g, r, types, b.c0, b.c1) or 0) >= 0.7), b.r0)
        return [], first_data

    # a wider non-data row below the pick (before the data) is the real name row: the pick was a
    # group / title row ("6hr | 8hr" over "OP vs MS | OP vs MA ...", blank rows allowed between)
    r = header + 1
    while r <= min(b.r1, header + 4):
        cells = g.row_cells(r, b.c0, b.c1)
        if cells:
            dl = _data_like(g, r, types, b.c0, b.c1)
            if dl is not None and dl >= 0.3 or any(_digit_heavy(g.rows[r][c]) for c in cells):
                break
            if len(cells) > len(g.row_cells(header, b.c0, b.c1)) and not caption_like(g, r, b.c0, b.c1):
                header = r
        r += 1
    rows = [header]
    # group names over sub-names: up to 2 non-data rows right above with 2+ cells, no more than the header
    width = len(g.row_cells(header, b.c0, b.c1))
    above = header - 1
    while above >= b.r0 and above >= header - 2:
        cells = g.row_cells(above, b.c0, b.c1)
        dl = _data_like(g, above, types, b.c0, b.c1)
        if not (2 <= len(cells) <= width and (dl is None or dl < 0.3)) or caption_like(g, above, b.c0, b.c1):
            break
        rows.insert(0, above)
        above -= 1
    # units / sub-name rows below: non-data rows with text over numeric columns (one blank row allowed)
    r = header + 1
    while r <= min(b.r1, header + 3):
        cells = g.row_cells(r, b.c0, b.c1)
        if not cells:
            if r + 1 <= b.r1 and r == header + 1 and g.row_cells(r + 1, b.c0, b.c1) \
                    and (_data_like(g, r + 1, types, b.c0, b.c1) or 0) < 0.3 \
                    and not any(_digit_heavy(g.rows[r + 1][c]) for c in g.row_cells(r + 1, b.c0, b.c1)):
                r += 1
                continue
            break
        # units count "-" (dimensionless) as a unit, not as a missing value
        nums = [c for c in cells if types.get(c) == "num"]
        dl = sum(is_num(g.rows[r][c]) for c in nums) / len(nums) if nums else None
        if dl is None or dl >= 0.3 or any(_digit_heavy(g.rows[r][c]) for c in cells):
            break
        rows.append(r)
        r += 1
    return rows, rows[0]


def _split_groups(g: Grid, b: Block) -> list[Block]:
    """Side-by-side tables that share a row: a title row ("Box 1 ... Box 2") over a header whose
    names repeat under each title. Split at the titles; the title row becomes each one's caption."""
    group = None
    if len(b.header_rows) >= 2:
        group = b.header_rows[0]
    elif b.caption_rows and b.caption_rows[-1] == b.start - 1:
        group = b.start - 1
    if group is None or not b.header_rows:
        return [b]
    starts = g.row_cells(group, b.c0, b.c1)
    head = b.header_rows[-1]
    # a key column left of the first group ("Time | Air: Mean, Error | O2: Mean, Error") is shared: one table
    if starts and starts[0] > b.c0 and g.f(head, b.c0):
        return [b]
    if len(starts) < 2 or len(starts) * 2 > len(g.row_cells(head, b.c0, b.c1)):
        return [b]
    bounds = [b.c0] + starts[1:] + [b.c1 + 1]
    segs = [(bounds[i], bounds[i + 1] - 1) for i in range(len(bounds) - 1)]
    if any(z - a < 1 for a, z in segs):
        return [b]
    names = [set(_names(g, head, a, z)) for a, z in segs]
    if not all(names) or not any(names[i] & names[j] for i in range(len(segs)) for j in range(i + 1, len(segs))):
        return [b]
    out = []
    for a, z in segs:
        box = _trim(g, b.start, b.r1, a, z)
        if box is None:
            continue
        nb = Block(b.start, box[1], box[2], box[3], kind=b.kind)
        nb.header_rows = [h for h in b.header_rows if h != group]
        nb.start = nb.header_rows[0] if nb.header_rows else b.start
        nb.caption_rows = sorted(set(b.caption_rows) | {group})
        out.append(nb)
    return out or [b]


def name_row(g: Grid, b: Block):
    """The header row with the most filled cells (topmost on ties); rows below it are units, rows
    above it are group rows (Cedric, 2026-11-27: names from one row, units kept as metadata)."""
    if not b.header_rows:
        return None
    return max(b.header_rows, key=lambda r: (len(g.row_cells(r, b.c0, b.c1)), -r))


def _segments(g: Grid, r: int, c0: int, c1: int):
    """Column segments of row r that repeat the same names ("Time | Radius | Time | Radius"); [] if none."""
    cs = g.row_cells(r, c0, c1)
    if len(cs) < 4:
        return []
    nm = [g.rows[r][c].strip().casefold() for c in cs]
    starts = [i for i, n in enumerate(nm) if n == nm[0]]
    if len(starts) < 2:
        return []
    bounds = starts + [len(cs)]
    seq = {tuple(nm[bounds[i]:bounds[i + 1]]) for i in range(len(starts))}
    if len(seq) != 1 or len(next(iter(seq))) < 2:
        return []
    return [(cs[bounds[i]], cs[bounds[i + 1] - 1]) for i in range(len(starts))]


def _split_segments(g: Grid, b: Block) -> list[Block]:
    """Titles over repeated column names in one block: one part per repeat (same schema, grouped later)."""
    nr = name_row(g, b)
    segs = _segments(g, nr, b.c0, b.c1) if nr is not None else []
    if not segs:
        return [b]
    units = [h for h in b.header_rows if h > nr]
    groups = [h for h in b.header_rows if h < nr]
    # cut between two repeats at an empty column if there is one (row labels left of a repeat's
    # names belong to it), else right before the next repeat
    cuts = []
    for i in range(len(segs) - 1):
        gap = [c for c in range(segs[i][1] + 1, segs[i + 1][0]) if not any(g.f(r, c) for r in range(nr, b.r1 + 1))]
        cuts.append(gap[0] if gap else segs[i + 1][0] - 1)
    edges = [b.c0 - 1] + cuts + [b.c1]
    out = []
    for i in range(len(segs)):
        a, z = edges[i] + 1, edges[i + 1]
        box = _trim(g, nr, b.r1, a, z)
        if box is None:
            continue
        nb = Block(nr, box[1], box[2], box[3], kind=b.kind)
        nb.header_rows, nb.start = [nr] + units, nr
        nb.caption_rows = sorted(set(b.caption_rows) | set(groups))
        out.append(nb)
    return out or [b]


def _continuations(g: Grid, tables: list[Block]) -> list[Block]:
    """A headerless block right under a table with the same columns (2+ blank rows between) is more of
    that table, not a new one."""
    tables = sorted(tables, key=lambda b: (b.c0, b.r0))
    out: list[Block] = []
    for b in tables:
        prev = next((p for p in reversed(out) if p.c0 == b.c0 and p.c1 == b.c1 and p.r1 < b.r0), None)
        if (prev is not None and not b.header_rows and prev.header_rows and b.r0 - prev.r1 <= 4
                and b.c1 - b.c0 >= 1 and all(not g.row_cells(r, b.c0, b.c1) or caption_like(g, r, b.c0, b.c1)
                                             for r in range(prev.r1 + 1, b.start))):
            body = lambda x: list(range(x.start + (len(x.header_rows) if x.header_rows else 0), x.r1 + 1))[:40]
            ta, tb = _col_types(g, body(prev), prev.c0, prev.c1), _col_types(g, body(b), b.c0, b.c1)
            agree = [c for c in ta if ta[c] and tb.get(c) and ta[c] == tb[c]]
            if len(agree) >= 0.8 * len([c for c in ta if ta[c]]):
                prev.r1 = b.r1
                continue
        out.append(b)
    return out


def _merge_lists(g: Grid, tables: list[Block]) -> list[Block]:
    """Single text columns side by side that start on the same row ("Category | | Subcategory 1 | |
    Primary subject", each a list) are one table of lists with that row as header, empty columns
    between them dropped. Split apart they were headerless one-column tables, all but one skipped."""
    lists = [b for b in tables if b.c0 == b.c1 and b.r1 - b.r0 >= 2
             and not any(is_num(v) for r in range(b.r0, min(b.r1, b.r0 + 30) + 1) for v in [g.rows[r][b.c0]] if v.strip())]
    by_row: dict = {}
    for b in lists:
        by_row.setdefault(b.r0, []).append(b)
    out = list(tables)
    for r0, bs in by_row.items():
        if len(bs) < 2:
            continue
        bs.sort(key=lambda b: b.c0)
        # only empty columns between them, over their rows
        r1 = max(b.r1 for b in bs)
        cols = [b.c0 for b in bs]
        between = [c for c in range(cols[0], cols[-1] + 1) if c not in cols]
        if any(g.f(r, c) for c in between for r in range(r0, r1 + 1)):
            continue
        m = Block(r0, r1, cols[0], cols[-1], kind="table")
        m.header_rows, m.start, m.col_list = [r0], r0, cols
        for b in bs:
            out.remove(b)
        out.append(m)
    return out


def _attach_far_headers(g: Grid, tables: list[Block]) -> list[Block]:
    """A one-row block of names a few blank rows above a headerless table, over its columns
    (GraphPad-style layouts), is that table's header."""
    out = list(tables)
    for h in tables:
        if h.r0 != h.r1:
            continue
        cells = g.row_cells(h.r0, h.c0, h.c1)
        if len(cells) < 2 or any(is_num(g.rows[h.r0][c]) for c in cells):
            continue
        below = [b for b in tables if b is not h and not b.header_rows and 0 < b.r0 - h.r1 <= 5
                 and b.c0 <= h.c0 and b.c1 >= h.c1 and b.r1 > b.r0]
        if not below:
            continue
        b = min(below, key=lambda x: x.r0)
        if any(g.row_cells(r, b.c0, b.c1) for r in range(h.r1 + 1, b.r0)):
            continue
        b.r0, b.start, b.header_rows = h.r0, h.r0, [h.r0]
        b.caption_rows = [r for r in range(h.r0 + 1, _first_data(g, b)) if g.row_cells(r, b.c0, b.c1)]
        out.remove(h)
    return out


def _first_data(g: Grid, b: Block) -> int:
    for r in range(b.start + 1, b.r1 + 1):
        if len(g.row_cells(r, b.c0, b.c1)) >= 2:
            return r
    return b.r1


def _trim_title_columns(g: Grid, b: Block) -> None:
    """Edge columns that are empty from the name row down only hold a title ("Figure 1.B" left of
    the header's group row): cut them off, and group rows left with one cell become captions."""
    if not b.header_rows:
        return
    nr = name_row(g, b)
    c0, c1 = b.c0, b.c1
    while c0 < c1 and not any(g.f(r, c0) for r in range(nr, b.r1 + 1)):
        c0 += 1
    while c1 > c0 and not any(g.f(r, c1) for r in range(nr, b.r1 + 1)):
        c1 -= 1
    if (c0, c1) == (b.c0, b.c1) or c1 - c0 < 1:
        return
    # only when every row the cut touches is left with one cell (a title), not a group row of panels
    cut_cols = [c for c in range(b.c0, b.c1 + 1) if c < c0 or c > c1]
    touched = [h for h in range(b.r0, nr) if any(g.f(h, c) for c in cut_cols)]
    if any(len(g.row_cells(h, c0, c1)) >= 2 for h in touched):
        return
    b.c0, b.c1 = c0, c1
    keep = [h for h in b.header_rows if h >= nr or len(g.row_cells(h, c0, c1)) >= 2]
    b.caption_rows = sorted(set(b.caption_rows) | (set(b.header_rows) - set(keep)))
    b.header_rows = keep
    b.start = keep[0]


def _repeated_headers(g: Grid, tables: list[Block]) -> None:
    """A headerless block whose first row repeats another block's first or name row, with some text in
    it ("Time (min) | 1 | 2 | 3" printed over each panel), has that row as its header."""
    def first(b):
        r = b.header_rows[0] if b.header_rows else b.start
        return r, tuple(_names(g, r, b.c0, b.c1))
    for b in tables:
        if b.header_rows or b.r1 - b.start < 2:
            continue
        r, mine = first(b)
        if len(mine) < 2 or all(is_num(v) for v in mine):
            continue
        for o in tables:
            if o is b:
                continue
            cands = {first(o)[1]}
            if o.header_rows:
                nr = name_row(g, o)
                cands.add(tuple(_names(g, nr, o.c0, o.c1)))
            if mine in cands:
                b.header_rows, b.start = [r], r
                b.caption_rows = [q for q in b.caption_rows if q < r]
                break


def _schema(g: Grid, b: Block):
    nr = name_row(g, b)
    if nr is None:
        return None
    names = tuple(_names(g, nr, b.c0, b.c1))
    return names if len(names) >= 2 else None


# ---------------------------------------------------------------- sheet kind

def _sheet_kind(g: Grid, name: str, tables: list[Block], file_name: str = "") -> str:
    cells = [c for row in g.rows for c in row if filled(c)]
    if not cells:
        return "empty"
    if file_name and DOC_FILES.search(file_name):
        return "doc"
    if name and DOC_NAMES.search(name.strip()):
        return "doc"
    numeric = sum(is_num(c) for c in cells) / len(cells)
    longtext = sum(len(c) > 60 and " " in c for c in cells) / len(cells)
    if not tables:
        return "doc"
    if numeric < 0.05 and longtext > 0.25:
        return "doc"
    return "data"


# ---------------------------------------------------------------- 5. assemble

def detect(rows: list[list[str]], sheet_name: str = "", file_name: str = "") -> dict:
    """{"kind", "tables": [{rows, cols, header_rows, caption_rows, dataset, kind}]} for one sheet.

    rows[1] is None when the table runs to the end of what was read."""
    g = Grid(rows)
    if g.h == 0 or g.w == 0:
        return {"kind": "empty", "tables": []}
    blocks = xy_cut(g, 0, g.h - 1, 0, g.w - 1)
    for b in blocks:
        b.kind = _block_kind(g, b)
    tables = [b for b in blocks if b.kind in ("table", "small")]
    for b in tables:
        b.header_rows, b.start = _header(g, b)
        b.caption_rows = [r for r in range(b.r0, b.start) if g.row_cells(r, b.c0, b.c1)]
    tables = _merge_lists(g, tables)
    tables = _attach_far_headers(g, tables)
    for b in tables:
        _trim_title_columns(g, b)
    tables = [p for b in tables for p in _split_groups(g, b)]
    tables = [p for b in tables for p in _split_segments(g, b)]
    tables = _continuations(g, tables)
    _repeated_headers(g, tables)
    # text blocks just above (within 2 rows) or left of a table become its caption
    for t in [b for b in blocks if b.kind == "text"]:
        best = None
        for b in tables:
            above = t.r1 < b.start and b.start - t.r1 <= 3 and t.c0 <= b.c1 and t.c1 >= b.c0 - 1
            left = t.c1 < b.c0 and b.c0 - t.c1 <= 2 and t.r0 <= b.start + 1 and t.r1 >= b.r0 - 2
            if above or left:
                d = (b.start - t.r1) if above else (b.c0 - t.c1)
                if best is None or d < best[0]:
                    best = (d, b)
        if best:
            best[1].caption_rows = sorted(set(best[1].caption_rows) | set(range(t.r0, t.r1 + 1)))
    kind = _sheet_kind(g, sheet_name, [b for b in tables if b.kind == "table"], file_name)
    # same column names (2+) in one sheet: one dataset, the blocks are its parts
    by_schema: dict = {}
    for b in tables:
        sig = _schema(g, b)
        if sig is not None:
            by_schema.setdefault(sig, []).append(b)
    group_of = {}
    for members in by_schema.values():
        if len(members) >= 2:
            gid = len({v for v in group_of.values()}) + 1
            for b in members:
                group_of[id(b)] = gid
    area = lambda b: (b.r1 - b.start + 1) * (b.c1 - b.c0 + 1)
    # main dataset: the biggest table or group (by summed area)
    sizes: dict = {}
    for b in tables:
        k = group_of.get(id(b), ("t", id(b)))
        sizes[k] = sizes.get(k, 0) + area(b)
    main = max(sizes, key=sizes.get) if sizes else None
    tables.sort(key=lambda b: (-sizes[group_of.get(id(b), ("t", id(b)))], b.r0, b.c0))
    out, skipped = [], 0
    for b in tables:
        k = group_of.get(id(b), ("t", id(b)))
        nrows = b.r1 - b.start + 1 - len([r for r in b.header_rows if r >= b.start])
        tiny = nrows < 3 or b.c1 - b.c0 + 1 < 2
        is_dataset = kind == "data" and b.kind == "table" and (k == main or k in group_of.values() or not tiny)
        if kind == "data" and not is_dataset:
            skipped += 1
        nr = name_row(g, b)
        out.append({
            "rows": [b.start, None if b.r1 == g.h - 1 else b.r1],
            "cols": [b.c0, b.c1],
            **({"col_list": b.col_list} if b.col_list else {}),
            "header_rows": b.header_rows,
            "name_row": nr,
            "unit_rows": [h for h in b.header_rows if nr is not None and h > nr],
            "group_rows": [h for h in b.header_rows if nr is not None and h < nr],
            "caption_rows": b.caption_rows,
            "kind": b.kind,
            "group": group_of.get(id(b)),
            "dataset": is_dataset,
        })
    return {"kind": kind, "tables": out, "skipped_small": skipped}
