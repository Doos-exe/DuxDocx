"""Recognize rectangular table grids in an already parsed pdfminer page."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from math import isfinite

from pdfminer.layout import LTChar, LTContainer, LTImage, LTLine, LTRect, LTTextLineHorizontal

# A heavily illustrated page can contain many paths. Fall back to text once
# table recognition exceeds these budgets, without dropping document text.
MAX_EDGES = 2048
MAX_CELLS = 1024


def _snap(value, axes):
    index = bisect_left(axes, value)
    nearest = min(axes[max(0,index-1):index+1], key=lambda x: abs(x-value), default=value)
    return nearest if abs(nearest-value) <= 1.5 else round(value)


def _spans(edges, perpendicular):
    """Join touching segments, then group parallel rules with the same span."""
    by_position = defaultdict(list)
    for position, start, end in edges:
        by_position[round(position)].append((_snap(start, perpendicular), _snap(end, perpendicular)))
    spans = defaultdict(set)
    for position, segments in by_position.items():
        segments.sort()
        start, end = segments[0]
        for left, right in segments[1:]:
            if left <= end + 1:
                end = max(end, right)
            else:
                spans[start, end].add(position)
                start, end = left, right
        spans[start, end].add(position)
    return spans


def _interior_rules(spans, lo, hi, start, end):
    by_axis = defaultdict(list)
    for (a, b), axes in spans.items():
        if start - 1 <= a < b <= end + 1:
            for axis in axes:
                if lo <= axis <= hi:
                    by_axis[axis].append((a, b))
    return by_axis


@dataclass
class Grid:
    xs: list
    ys: list  # PDF coordinates increase from bottom to top.
    owners: dict = field(default_factory=dict)
    spans: dict = field(default_factory=dict)

    def locate(self, lines):
        """Assign glyphs to actual cells, including those spanning a divider."""
        cells = defaultdict(list)
        matched = set()
        for line in lines:
            if (line.x1 <= self.xs[0] or line.x0 >= self.xs[-1]
                    or line.y1 <= self.ys[0] or line.y0 >= self.ys[-1]):
                continue
            if not isinstance(line, LTTextLineHorizontal):
                return None
            row = len(self.ys) - 1 - bisect_right(self.ys, (line.y0 + line.y1) / 2)
            if not 0 <= row < len(self.ys) - 1:
                return None
            whole = self._cell(row, line)
            if whole is not None:
                cells[whole].append(line)
            else:
                parts = []
                for item in line:
                    if isinstance(item, LTChar):
                        key = self._cell(row, item)
                        if key is None:
                            return None
                        if not parts or key != parts[-1][0]:
                            parts.append((key, LTTextLineHorizontal(word_margin=0)))
                        parts[-1][1].add(item)
                    elif parts:
                        LTContainer.add(parts[-1][1], item)
                if not parts:
                    return None
                for key, part in parts:
                    cells[key].append(part)
            matched.add(line)
        if len({r for r, c in cells}) < 2 or len({c for r, c in cells}) < 2:
            return None
        return matched, cells

    def _cell(self, row, item):
        col = bisect_right(self.xs, (item.x0 + item.x1) / 2) - 1
        if not 0 <= col < len(self.xs) - 1:
            return None
        r, c = self.owners.get((row, col), (row, col))
        height, width = self.spans.get((r, c), (1, 1))
        tolerance = max(1, min(2.5, item.height * 0.15))
        if (item.x0 >= self.xs[c] - tolerance and item.x1 <= self.xs[c + width] + tolerance
                and item.y0 >= self.ys[-1-r-height] - tolerance and item.y1 <= self.ys[-1-r] + tolerance):
            return r, c
        return None


def _ruled_grid(horizontal, vertical, left, right, bottom, top, budget):
    h = _interior_rules(horizontal, bottom, top, left, right)
    v = _interior_rules(vertical, left, right, bottom, top)
    # An underline inside a cell has free endpoints. Only a segment meeting
    # perpendicular rules at both ends can introduce a row or column boundary.
    while True:
        h_complete = {axis: pieces for axis,pieces in h.items()
                      if any(a in v and b in v for a,b in pieces)}
        v_complete = {axis: pieces for axis,pieces in v.items()
                      if any(a in h_complete and b in h_complete for a,b in pieces)}
        if len(h_complete) == len(h) and len(v_complete) == len(v):
            break
        h, v = h_complete, v_complete
    xs, ys = sorted(v), sorted(h, reverse=True)
    rows, cols = len(ys) - 1, len(xs) - 1
    if rows < 2 or not 2 <= cols <= 63 or rows * cols > budget:
        return None

    def closed(rules, a, b):
        return any(lo <= a+1 and hi >= b-1 for lo, hi in rules)

    # Missing dividers join adjacent slots. A Word merge must form a rectangle
    # with no ruled edge in its interior.
    slots = {(r, c) for r in range(rows) for c in range(cols)}
    neighbors = defaultdict(list)
    walls = set()
    for r, c in slots:
        for other, divider in (
            ((r, c+1), closed(v[xs[c+1]], ys[r+1], ys[r])),
            ((r+1, c), closed(h[ys[r+1]], xs[c], xs[c+1])),
        ):
            if other in slots:
                if divider:
                    walls.add(((r, c), other))
                else:
                    neighbors[r, c].append(other)
                    neighbors[other].append((r, c))
    grid = Grid(xs, ys[::-1])
    while slots:
        first = slots.pop()
        group, pending = {first}, [first]
        while pending:
            for pos in neighbors[pending.pop()]:
                if pos in slots:
                    slots.remove(pos)
                    group.add(pos)
                    pending.append(pos)
        if len(group) == 1:
            continue
        rr, cc = zip(*group)
        height, width = max(rr)-min(rr)+1, max(cc)-min(cc)+1
        if len(group) != height*width or any(
            ((r, c), n) in walls and n in group for r,c in group for n in ((r,c+1),(r+1,c))
        ):
            return None
        owner = min(rr), min(cc)
        grid.spans[owner] = height, width
        grid.owners.update(dict.fromkeys(group, owner))
    return grid


def find_grids(elements):
    horizontal, vertical = [], []
    for item in elements:
        if not isinstance(item, (LTLine, LTRect)) or not all(isfinite(v) for v in item.bbox):
            continue
        x0, y0, x1, y1 = item.bbox
        if isinstance(item, LTLine) and item.stroke:
            if y0 == y1 and x1 > x0:
                horizontal.append((y0, x0, x1))
            elif x0 == x1 and y1 > y0:
                vertical.append((x0, y0, y1))
        elif isinstance(item, LTRect) and (item.stroke or item.fill):
            if item.height <= 2 < item.width:
                horizontal.append(((y0 + y1) / 2, x0, x1))
            elif item.width <= 2 < item.height:
                vertical.append(((x0 + x1) / 2, y0, y1))
            elif item.stroke:
                horizontal.extend([(y0, x0, x1), (y1, x0, x1)])
                vertical.extend([(x0, y0, y1), (x1, y0, y1)])
        if len(horizontal) + len(vertical) > MAX_EDGES:
            return []

    return grids_from_edges(horizontal, vertical, MAX_CELLS)


def grids_from_edges(horizontal, vertical, budget):
    xs = sorted({round(pos) for pos, a, b in vertical})
    ys = sorted({round(pos) for pos, a, b in horizontal})
    horizontal, vertical = _spans(horizontal, xs), _spans(vertical, ys)
    bounds = []
    for (left, right), heights in horizontal.items():
        if len(heights) >= 2:
            for (bottom, top), positions in vertical.items():
                if left in positions and right in positions and bottom in heights and top in heights:
                    bounds.append((left, right, bottom, top))
    grids = []
    for left, right, bottom, top in sorted(bounds, key=lambda b: -(b[1]-b[0])*(b[3]-b[2])):
        if any(g.xs[0] <= left and g.xs[-1] >= right and g.ys[0] <= bottom and g.ys[-1] >= top for g in grids):
            continue
        grid = _ruled_grid(horizontal, vertical, left, right, bottom, top, budget)
        if grid:
            grids.append(grid)
            budget -= (len(grid.xs)-1)*(len(grid.ys)-1)
    return grids


def aligned_text_grids(lines, elements):
    """Infer a borderless table from recurring columns of short aligned entries."""
    if len(lines) < 5 or len(lines) > 3000:
        return
    rows = []
    for line in sorted(lines, key=lambda obj: (-obj.y1, obj.x0)):
        if not isinstance(line, LTTextLineHorizontal):
            continue
        if not rows or abs(rows[-1][0].y1 - line.y1) > max(2, line.height * 0.25):
            rows.append([])
        rows[-1].append(line)
    for row in rows:
        row.sort(key=lambda line: line.x0)

    index = 0
    while index < len(rows):
        header = rows[index]
        index += 1
        if not 2 <= len(header) <= 12:
            continue
        def match(line):
            distances = [min(abs(line.x0-h.x0), abs(line.x1-h.x1)) for h in header]
            c = min(range(len(header)), key=distances.__getitem__)
            return c, distances[c]
        starts = [line.x0 for line in header]
        band = [header]
        end = index
        while end < len(rows):
            row = rows[end]
            gap = band[-1][0].y1 - row[0].y1
            if gap > max(36, header[0].height * 3) or gap < 1:
                break
            matches = [match(line) for line in row]
            cols = [c for c, distance in matches]
            if (len(cols) != len(set(cols)) or any(distance > 4 for c, distance in matches)
                    or any(len(line.get_text().strip()) > 65 for line in row)):
                break
            band.append(row)
            end += 1
        # Require two populated rows and a third aligned row. A short value
        # column and a real gutter help distinguish tables from newspaper text.
        if len(band) < 3 or sum(len(row) == len(header) for row in band) < 2:
            continue
        if len(band) * len(header) > MAX_CELLS:
            continue
        columns = [[] for _ in starts]
        for row in band:
            for line in row:
                c, _ = match(line)
                columns[c].append(line)
        if not any(max(len(v.get_text().strip()) for v in column) <= 18 for column in columns):
            continue
        starts = [min(v.x0 for v in column) for column in columns]
        ends = [max(v.x1 for v in column) for column in columns]
        if any(a + 10 > b for a,b in zip(ends, starts[1:])):
            continue
        xs = [starts[0]-2] + [(a+b)/2 for a,b in zip(ends, starts[1:])] + [ends[-1]+2]
        tops = [max(v.y1 for v in row) for row in band]
        bottoms = [min(v.y0 for v in row) for row in band]
        ys = [tops[0]+2] + [(a+b)/2 for a,b in zip(bottoms, tops[1:])] + [bottoms[-1]-2]
        if any(isinstance(obj, (LTLine, LTRect, LTImage)) and obj.x1 >= xs[0] and obj.x0 <= xs[-1]
               and obj.y1 >= ys[-1] and obj.y0 <= ys[0] for obj in elements):
            continue
        yield Grid(xs, ys[::-1])
        index = end
