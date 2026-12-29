"""Find regions of the device for DFX partitions, from their size

Quartus has no command telling where the logic, memory and DSP columns of
a device are, but its Fitter reports what is in each Logic Lock region.
The map comes from one run of it, on a design with one register per
cell of the map: a column of the chip planner, `BAND` rows high. The
region of each register is its cell and half of the chip, for the Fitter
to have room; what a cell has is what it adds to that half.

Regions are rectangles of whole cells, following the partial
reconfiguration user guide of Altera:

- on few sectors, which are configured as a whole
- with a routing region, one unit larger on each side, one unit inside the
  sectors: the region is two units inside
- in half a sector, never on the rows of another partition, as row clocks
  can't be shared (error 19446), and with room for both routing regions in
  between
- without splitting a DSP block, which is two columns wide: the Fitter
  refuses it (error 22255)
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ..vivado.dfx_region import RegionError, Request, amounts, shortages

__all__ = ["PROBE", "RESOURCES", "ChipMap", "Region", "bounds_parse", "probe_files", "regions_find"]

BAND = 4

# Of an ALM, as Quartus counts them: combinational ALUTs, and registers
ALM = {"luts": 2, "registers": 4}
RESOURCES = ("luts", "registers", "brams", "dsps")

# Units from the edge of a sector to a region
MARGIN = 2

# Columns from the middle of a sector to where its row clocks may part:
# halves are not of the same width (29 and 32 columns on Agilex 5)
MIDDLE = 3

# Combinations of regions to try before giving up
SEARCH_LIMIT = 50000

PROBE = "device_map"

_VERILOG = """\
module gbs_probe(input c, input d, output reg q);
  always @(posedge c) q <= d;
endmodule

module {top}(input c, input d, output q);
  wire [{count}:0] s;
  assign s[0] = d;
  assign q = s[{count}];
  genvar i;
  generate for (i = 0; i < {count}; i = i + 1) begin: g
    (* preserve, dont_merge *) gbs_probe u(.c(c), .d(s[i]), .q(s[i + 1]));
  end endgenerate
endmodule
"""


def _cells(width: int, height: int) -> list[tuple[int, int]]:
    return [(x, y) for x in range(width) for y in range(0, height, BAND)]


def probe_files(part: str, size: tuple[int, int] | None) -> dict[str, str]:
    """Quartus project making the map, as file names and contents

    Args:
        part: The device
        size: Columns and rows of the chip. When unknown, the Fitter
            fails on a region out of the chip, and tells its bounds.
    """
    cells = _cells(*size) if size else [(0, 0)]
    lines = [
        f"set_global_assignment -name DEVICE {part}",
        f"set_global_assignment -name TOP_LEVEL_ENTITY {PROBE}",
        f"set_global_assignment -name VERILOG_FILE {PROBE}.v",
        f"set_global_assignment -name SDC_FILE {PROBE}.sdc",
    ]
    for i, (x, y) in enumerate(cells):
        if size:
            width, height = size
            first, last = _shared(x, width)
            region = (f"X{first} Y0 X{last} Y{height - 1}; "
                      f"X{x} Y{y} X{x} Y{min(y + BAND, height) - 1}")
        else:
            region = "X99999 Y99999 X99999 Y99999"
        lines += [
            f'set_instance_assignment -name PLACE_REGION "{region}" -to "g[{i}].u"',
            f'set_instance_assignment -name CORE_ONLY_PLACE_REGION ON -to "g[{i}].u"',
            f'set_instance_assignment -name REGION_NAME cell_{x}_{y} -to "g[{i}].u"',
        ]
    return {
        f"{PROBE}.qpf": f'PROJECT_REVISION = "{PROBE}"\n',
        f"{PROBE}.qsf": "\n".join(lines) + "\n",
        f"{PROBE}.sdc": "create_clock -period 20 [get_ports c]\n",
        f"{PROBE}.v": _VERILOG.format(top=PROBE, count=len(cells)),
    }


def _shared(x: int, width: int) -> tuple[int, int]:
    """Columns of the half of the chip a cell is not in"""
    return (width // 2, width - 1) if x < width // 2 else (0, width // 2 - 1)


def bounds_parse(messages: str) -> tuple[int, int]:
    """Columns and rows of the chip, from the error of the Fitter"""
    match = re.search(r"chip bounds of \(0, 0\) to \((\d+), (\d+)\)", messages)
    if match is None:
        said = [line for line in messages.splitlines() if line.strip()][-8:]
        raise RegionError("Quartus does not tell the size of the chip: give a 'region'. "
                          "It said:\n" + "\n".join(said))
    return int(match[1]) + 1, int(match[2]) + 1


_STATISTICS = {"ALMs needed [=A-B+C]": "alms", "M20Ks": "brams",
               "DSP Blocks needed [=A-B]": "dsps"}


@dataclass(frozen=True)
class Region:
    """Rectangle of the chip planner, corners included"""
    left: int
    bottom: int
    right: int
    top: int
    capacity: Mapping[str, float]
    sectors: frozenset[tuple[int, int]]
    # Halves of sectors it has row clocks of: sector, and side
    halves: frozenset[tuple[int, int, int]]

    @property
    def coordinates(self) -> str:
        return f"X{self.left}_Y{self.bottom}:X{self.right}_Y{self.top}"

    def clear_of(self, other: "Region") -> bool:
        """Whether both can be reconfigured on their own"""
        return (not self.halves & other.halves
                or self.top + MARGIN < other.bottom or other.top + MARGIN < self.bottom)


@dataclass
class ChipMap:
    """What each cell has, and where sectors are"""
    cells: dict[tuple[int, int], dict[str, int]]
    # Columns and rows of each sector
    sectors: dict[tuple[int, int], tuple[range, range]]

    @classmethod
    def parse(cls, report: str, size: tuple[int, int]) -> "ChipMap":
        """Read the placement report of the probe"""
        found: dict[str, dict[str, int]] = {}
        names: list[str] = []
        for line in report.splitlines():
            fields = [f.strip() for f in line.strip().strip(";").split(";")]
            if fields[0] == "Statistic":
                names = fields[1:]
            elif fields[0] in _STATISTICS:
                for name, value in zip(names, fields[1:]):
                    count = re.search(r"/ ([\d,]+)", value)
                    if name.startswith("cell_") and count:
                        found.setdefault(name, {}).setdefault(
                            _STATISTICS[fields[0]], int(count[1].replace(",", "")))
        cells = {tuple(map(int, name.split("_")[1:])): counts for name, counts in found.items()}
        grid = re.search(r"Clock Region Size \(in Sectors\) *; *(\d+) x (\d+)", report)
        box = re.search(r"Clock Region Bounding Box *; *\((\d+), (\d+)\) to \((\d+), (\d+)\)",
                        report)
        if set(cells) != set(_cells(*size)) or grid is None or box is None:
            raise RegionError("gbs cannot read the resources of this device: give a 'region'")

        # Take out the half of the chip: some cells have nothing else
        for half in {_shared(x, size[0]) for x, _ in cells}:
            members = [c for (x, _), c in cells.items() if _shared(x, size[0]) == half]
            for kind in _STATISTICS.values():
                least = min(c.get(kind, 0) for c in members)
                for c in members:
                    c[kind] = c.get(kind, 0) - least

        columns, rows = map(int, grid.groups())
        x0, y0, x1, y1 = map(int, box.groups())
        return cls(cells, {
            (i, j): (cls._part(x0, x1 + 1, i, columns), cls._part(y0, y1 + 1, j, rows))
            for i in range(columns) for j in range(rows)})

    def to_json(self) -> dict:
        return {
            "cells": [[*place, counts] for place, counts in self.cells.items()],
            "sectors": [[*place, *((r.start, r.stop) for r in ranges)]
                        for place, ranges in self.sectors.items()]}

    @classmethod
    def from_json(cls, data: dict) -> "ChipMap":
        return cls({(x, y): counts for x, y, counts in data["cells"]},
                   {(i, j): (range(*columns), range(*rows))
                    for i, j, columns, rows in data["sectors"]})

    @staticmethod
    def _part(start: int, stop: int, index: int, count: int) -> range:
        length = stop - start
        return range(start + length * index // count, start + length * (index + 1) // count)

    def region(self, corners: tuple[int, int, int, int]) -> Region:
        """Region given by its corners, for others to go around"""
        left, bottom, right, top = corners
        return self._region(left, bottom, right, top, {}, frozenset(
            place for place, (columns, rows) in self.sectors.items()
            if left < columns.stop and columns.start <= right
            and bottom < rows.stop and rows.start <= top))

    def _region(self, left: int, bottom: int, right: int, top: int,
                capacity: dict[str, float], sectors: frozenset) -> Region:
        halves = set()
        for sector in sectors:
            columns, _ = self.sectors[sector]
            middle = (columns.start + columns.stop) / 2
            if left - 1 < middle + MIDDLE:
                halves.add((*sector, 0))
            if right + 1 > middle - MIDDLE:
                halves.add((*sector, 1))
        return Region(left, bottom, right, top, capacity, sectors, frozenset(halves))

    @property
    def total(self) -> dict[str, float]:
        return self._capacity([sum(c[k] for c in self.cells.values())
                               for k in _STATISTICS.values()])

    @staticmethod
    def _capacity(counts) -> dict[str, float]:
        alms, brams, dsps = counts
        return {**{name: alms * n for name, n in ALM.items()}, "brams": brams, "dsps": dsps}

    def _dsp_halves(self) -> set[int]:
        """Columns that can't be parted from the next one

        A DSP block is counted in one of its two columns, the other one,
        before or after, has nothing.
        """
        empty, dsps = set(), set()
        for x in {x for x, _ in self.cells}:
            column = [c for (cx, _), c in self.cells.items() if cx == x]
            if not any(any(c.values()) for c in column):
                empty.add(x)
            elif any(c["dsps"] for c in column):
                dsps.add(x)
        return ({x for x in empty if x + 1 in dsps}
                | {x for x in dsps if x + 1 in empty and x - 1 not in empty})

    def candidates(self, request: Request) -> list[Region]:
        """Smallest regions holding a partition, the best first

        That is close to the sector asked for, on few sectors, then small
        in width and height: long and thin ones are hard to route.
        """
        needs = _needs(request)
        near = _sector(request.near) if request.near else None
        kinds = list(_STATISTICS.values())
        halves = self._dsp_halves()

        def starts(x: int) -> bool:
            """Whether a region and its routing region may start there"""
            return not {x - 1, x - 2} & halves

        def ends(x: int) -> bool:
            return not {x, x + 1} & halves

        found = []
        places = [((i0, j0), (i1, j1)) for i0, j0 in self.sectors for i1, j1 in self.sectors
                  if i0 <= i1 and j0 <= j1]
        for (i0, j0), (i1, j1) in places:
            sectors = frozenset((i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1))
            columns = range(self.sectors[i0, j0][0].start + MARGIN,
                            self.sectors[i1, j1][0].stop - MARGIN)
            low = self.sectors[i0, j0][1].start + MARGIN
            high = self.sectors[i1, j1][1].stop - MARGIN
            bands = [y for y in range(0, high, BAND) if low <= y and y + BAND <= high]
            distance = max(abs(i - near[0]) + abs(j - near[1]) for i, j in sectors) if near else 0
            for b, bottom in enumerate(bands):
                stack = {x: [0] * len(kinds) for x in columns}
                for y in bands[b:]:
                    for x in columns:
                        stack[x] = [n + self.cells[x, y][k] for n, k in zip(stack[x], kinds)]
                    # Narrowest window from each column on
                    total = [0] * len(kinds)
                    right = columns.start
                    for left in columns:
                        while right < columns.stop and (
                                shortages(needs, self._capacity(total)) or not ends(right - 1)):
                            total = [a + b for a, b in zip(total, stack[right])]
                            right += 1
                        if shortages(needs, self._capacity(total)) or not ends(right - 1):
                            break
                        # Columns with nothing of use make it no better
                        if any(stack[left]) and starts(left):
                            region = self._region(left, bottom, right - 1, y + BAND - 1,
                                                  self._capacity(total), sectors)
                            found.append((
                                (distance, len(sectors),
                                 right - left + y + BAND - bottom, right - left, left, bottom),
                                region))
                        total = [a - b for a, b in zip(total, stack[left])]
        return [region for _, region in sorted(found, key=lambda f: f[0])]


def _needs(request: Request) -> dict[str, float]:
    needs = request.needs
    needs.pop("lutrams", None)
    return needs


def _sector(name: str) -> tuple[int, int]:
    x, y = re.fullmatch(r"X(\d+)Y(\d+)", name).groups()
    return int(x), int(y)


def regions_find(chip: ChipMap, requests: list[Request],
                 taken: Iterable[Region] = ()) -> dict[str, Region]:
    """Regions of partitions, apart from each other and from those taken

    Raises:
        RegionError: If there is no room
    """
    choices = {}
    for request in requests:
        unknown = [name for name, count in request.size.items()
                   if count and name not in RESOURCES]
        if unknown:
            raise RegionError(f"partition '{request.name}': {', '.join(unknown)} cannot be asked "
                              f"for with Quartus, only {', '.join(RESOURCES)}")
        if request.near and _sector(request.near) not in chip.sectors:
            raise RegionError(
                f"partition '{request.name}': no sector {request.near}, the device has "
                + ", ".join(f"X{i}Y{j}" for i, j in sorted(chip.sectors)))
        choices[request.name] = chip.candidates(request)
        if not choices[request.name]:
            raise RegionError(
                f"partition '{request.name}': no region for {amounts(request.size)}, "
                f"the whole device has {amounts(chip.total)}")

    # Those told where to go, then the largest: the others go around
    order = sorted(requests, key=lambda r: (
        not r.near, -sum(n / chip.total[k] for k, n in _needs(r).items() if chip.total[k])))
    steps = 0

    def place(chosen: list[Region]) -> list[Region] | None:
        nonlocal steps
        if len(chosen) == len(order):
            return chosen
        for region in choices[order[len(chosen)].name]:
            steps += 1
            if steps > SEARCH_LIMIT:
                return None
            if all(region.clear_of(other) for other in [*taken, *chosen]):
                result = place([*chosen, region])
                if result is not None:
                    return result
        return None

    taken = list(taken)
    chosen = place([])
    if chosen is None:
        raise RegionError(
            "no room for partitions "
            + "; ".join(f"{r.name} ({amounts(r.size)})" for r in requests)
            + ": ask for less, or give a 'near' or a 'region' to some")
    return {request.name: region for request, region in zip(order, chosen)}
