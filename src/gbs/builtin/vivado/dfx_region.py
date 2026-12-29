"""Search of the region of a reconfigurable partition from its size

The designer tells what the largest module uses; the region is a window
of the device holding it, found on a map Vivado writes (COLUMNS_TCL), so
gbs needs to know no device.

The map has the columns of sites of each clock region. Columns which are
reconfigured together make a unit (a pair of CLBs around an
interconnect, a CLB and the block RAM next to it...): a region has whole
units, or Vivado takes sites away from it. Units shared with something
else than logic, such as an I/O bank or the processor, are left out.

The shape follows the floorplanning rules of UG909, which depend on the
family:

- 7 series: whole clock regions, which resetting a module once loaded
  needs, and away from the partitions above and below
- UltraScale and later: short of the clock regions above and below, for
  the routing of modules to expand there. Configuration frames are a
  clock region high whatever the height of the region: less would not
  make the partial bitstream smaller.
- all: rectangles, going around as few other columns (clocks,
  configuration, I/O...) as possible
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from itertools import groupby
from typing import Iterator, Mapping

__all__ = ["COLUMNS_TCL", "FILL", "Device", "Region", "RegionError", "Request",
           "amounts", "regions_find", "shortages", "utilization_parse"]

# Part of the LUTs and registers of a region that modules may fill: a
# full slice region does not place or route. DSPs and memories may all
# be used.
FILL = {"luts": 0.75, "registers": 0.75, "lutrams": 0.75}

# UltraScale: CLBs in the height of a clock region, and those left out next
# to another one. Units are 5 CLBs high with a DSP or a block RAM, 15 with
# an URAM, and must not be cut.
CLOCK_REGION_CLBS = 60
MARGIN = 5
MARGIN_URAM = 15

# Combinations of regions to try before giving up
SEARCH_LIMIT = 50000

# gbs_dfx_columns writes the map:
#   family <7series or ultrascale>
#   bels <LUTs> <registers> of a slice
#   region <clock region> <column> <row> <super logic region>
#   column <clock region> <site type> <site prefix> <first Y> <last Y>
#          <sites> <tile column> <unit> <free>
#   gap <clock region> <tile column>, 7 series only: clocks, configuration
#       and other columns between those of logic. On UltraScale, they share
#       units with logic.
# A column is free if a module may have it: only logic in its unit, no
# fixed cell of the static design, and no pblock there.
COLUMNS_TCL = r"""
proc gbs_dfx_columns {path} {
  set taken [dict create]
  foreach pblock [get_pblocks -quiet] {
    foreach site [get_sites -quiet -of_objects $pblock] { dict set taken $site 1 }
  }
  set fixed [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE && IS_LOC_FIXED}]
  if {[llength $fixed]} {
    foreach site [get_sites -quiet -of_objects $fixed] { dict set taken $site 1 }
  }
  # 7 series interconnect columns go by two, back to back, which a region
  # must not split: both sides are one unit
  set pairs {}
  foreach tile [get_tiles -quiet -filter {TYPE == INT_L}] {
    lappend pairs [get_property COLUMN $tile]
  }
  set pairs [lsort -integer -unique $pairs]

  set f [open $path w]
  puts $f "family [expr {[llength $pairs] ? "7series" : "ultrascale"}]"
  set bels [get_bels -of_objects [lindex [get_sites -filter {SITE_TYPE == SLICEL}] 0]]
  puts $f "bels [llength [lsearch -all -regexp $bels {/[A-H]6LUT$}]] [llength [lsearch -all -regexp $bels {/[A-H]5?FF2?$}]]"
  set logic {NAME =~ SLICE_* || NAME =~ DSP* || NAME =~ RAMB36* || NAME =~ URAM288*}
  foreach region [get_clock_regions] {
    set corner [get_tiles -quiet [get_property TOP_LEFT_TILE $region]]
    puts $f "region $region [get_property COLUMN_INDEX $region] [get_property ROW_INDEX $region] [get_property SLR_REGION_ID $corner]"
  }
  if {[llength $pairs]} {
    set gaps {}
    foreach tile [get_tiles -quiet -filter {TYPE =~ CLK_HROW* || TYPE =~ CFG_CENTER* || TYPE =~ CFG_SECURITY* || TYPE =~ MONITOR* || TYPE =~ PCIE_BOT* || TYPE =~ PCIE_TOP* || TYPE =~ CMT_TOP* || TYPE =~ GT*_CHANNEL*}] {
      foreach region [get_clock_regions -quiet -of_objects $tile] {
        lappend gaps "gap $region [get_property COLUMN $tile]"
      }
    }
    foreach gap [lsort -unique $gaps] { puts $f $gap }
  }
  foreach region [get_clock_regions] {
    set columns [dict create]
    set used [dict create]
    foreach site [get_sites -quiet -of_objects $region -filter $logic] {
      regexp {^(.*_X\d+)Y(\d+)$} $site - prefix y
      dict lappend columns $prefix $y
      if {[dict exists $taken $site]} { dict set used $prefix 1 }
    }
    dict for {prefix ys} $columns {
      set ys [lsort -integer $ys]
      set site [get_sites ${prefix}Y[lindex $ys 0]]
      set tile [get_tiles -of_objects $site]
      set column [get_property COLUMN $tile]
      set unit $prefix
      set free [expr {![dict exists $used $prefix]}]
      foreach other [get_sites -quiet -of_objects [get_tiles -quiet -pu -of_objects $tile]] {
        if {[regexp {^((SLICE|DSP|RAMB36|URAM288)\w*_X\d+)Y} $other - name]} {
          lappend unit $name
        } elseif {![regexp {^(RAMB18|RAMBFIFO|TIEOFF|URAM_CAS)} $other]} {
          set free 0
        }
      }
      set unit [lindex [lsort -dictionary -unique $unit] 0]
      if {[llength $pairs]} {
        set best ""
        foreach left $pairs {
          set distance [expr {$column <= $left ? $left - $column : $column - $left - 1}]
          if {$best eq "" || $distance < $best} { set best $distance; set unit INT_$left }
        }
      }
      puts $f "column $region [get_property SITE_TYPE $site] $prefix [lindex $ys 0] [lindex $ys end] [llength $ys] $column $unit $free"
    }
  }
  close $f
}
"""


class RegionError(ValueError):
    """No region for the partitions"""


def amounts(resources: Mapping[str, float]) -> str:
    """Quantities of resources, in words"""
    return ", ".join(f"{count:g} {name}" for name, count in resources.items() if count)


def shortages(needs: Mapping[str, float], capacity: Mapping[str, float]) -> list[str]:
    """Resources something needs more of than there are"""
    return [f"{need:g} {name}, there are {capacity.get(name, 0):g}"
            for name, need in needs.items() if need > capacity.get(name, 0)]


# Lines of report_utilization, on every family
_UTILIZATION = {
    "luts": re.compile(r"(CLB|Slice) LUTs\*?"),
    "registers": re.compile(r"(CLB|Slice) Registers"),
    "lutrams": re.compile(r"LUT as Memory"),
    "dsps": re.compile(r"DSPs|DSP Slices"),
    "brams": re.compile(r"Block RAM Tile"),
    "urams": re.compile(r"URAM"),
}


def utilization_parse(report: str) -> tuple[dict[str, float], dict[str, float]]:
    """Resources used, and those of the part, from the text of report_utilization

    Some parts are larger dies which may not be filled: the map has more
    than the part is sold with.
    """
    used: dict[str, float] = {}
    available: dict[str, float] = {}
    for line in report.splitlines():
        fields = [f.strip() for f in line.split("|")]
        if len(fields) < 7:
            continue
        for name, pattern in _UTILIZATION.items():
            if name not in used and pattern.fullmatch(fields[1]):
                try:
                    used[name], available[name] = float(fields[2]), float(fields[-3])
                except ValueError:
                    pass
    return used, available


def _sum(items) -> dict[str, float]:
    total: dict[str, float] = {}
    for item in items:
        for name, count in item.items():
            total[name] = total.get(name, 0) + count
    return total


@dataclass
class _Column:
    """Column of sites of a clock region"""
    prefix: str
    first: int
    last: int
    capacity: dict[str, float]


@dataclass
class _Unit:
    """Columns of a clock region that are reconfigured together"""
    position: int
    clock_region: tuple[int, int]
    columns: list[_Column] = field(default_factory=list)
    free: bool = True

    @property
    def capacity(self) -> dict[str, float]:
        return _sum(c.capacity for c in self.columns)


@dataclass(frozen=True)
class Request:
    """Partition to find a region for"""
    name: str
    size: dict[str, int]
    near: str = ""

    @property
    def needs(self) -> dict[str, float]:
        """What the region must have for a module of that size to fit

        LUTs hold small memories in some columns only: unless told how
        many, have such a column.
        """
        needs = {name: count / FILL.get(name, 1) for name, count in self.size.items()}
        if needs.get("luts"):
            needs.setdefault("lutrams", 1)
        return needs


@dataclass
class Region:
    """Window of the device: units next to each other, on some rows"""
    ranges: list[str]
    capacity: dict[str, float]
    clock_regions: list[str]
    # Rows, and positions of the first and last units among those of the device
    rows: range
    first: int
    last: int
    # Clock regions away from the one asked for
    distance: int = 0

    def clear_of(self, other: "Region") -> bool:
        """Whether another region leaves a unit between them, or is on
        other rows"""
        return (self.rows.stop <= other.rows.start or other.rows.stop <= self.rows.start
                or self.last + 1 < other.first or other.last + 1 < self.first)

    def touches(self, other: "Region") -> bool:
        """Whether another region is right above or below"""
        return ((self.rows.stop == other.rows.start or other.rows.stop == self.rows.start)
                and self.first <= other.last and other.first <= self.last)


class Device:
    """Map of the device"""

    def __init__(self) -> None:
        self.rows: dict[int, dict[int, _Unit]] = {}
        self.slrs: dict[int, str] = {}
        self.clock_regions: dict[str, tuple[int, int]] = {}
        self.total: dict[str, float] = {}
        self.whole_clock_regions = False

    @classmethod
    def parse(cls, text: str) -> "Device":
        device = cls()
        luts = registers = 0
        units: dict[tuple[str, str], _Unit] = {}
        for line in text.splitlines():
            kind, *fields = line.split()
            if kind == "bels":
                luts, registers = map(int, fields)
            elif kind == "family":
                device.whole_clock_regions = fields[0] == "7series"
            elif kind == "gap":
                region, position = fields
                units[region, f"gap {position}"] = _Unit(
                    int(position), device.clock_regions[region], free=False)
            elif kind == "region":
                name, column, row, slr = fields
                device.clock_regions[name] = int(column), int(row)
                device.slrs[int(row)] = slr
            elif kind == "column":
                region, site, prefix, first, last, sites, position, unit, free = fields
                count = int(sites)
                if site.startswith("SLICE"):
                    capacity = {"luts": count * luts, "registers": count * registers}
                    if site == "SLICEM":
                        capacity["lutrams"] = count * luts
                elif prefix.startswith("RAMB"):
                    capacity = {"brams": count}
                elif prefix.startswith("URAM"):
                    capacity = {"urams": count}
                else:
                    capacity = {"dsps": count}
                entry = units.setdefault((region, unit), _Unit(
                    int(position), device.clock_regions[region]))
                entry.position = min(entry.position, int(position))
                entry.free = entry.free and free == "1"
                entry.columns.append(_Column(prefix, int(first), int(last), capacity))
        for unit in units.values():
            device.rows.setdefault(unit.clock_region[1], {})[unit.position] = unit
        device.total = _sum(u.capacity for u in units.values())
        return device

    @property
    def usable(self) -> dict[str, float]:
        """What regions may have"""
        return _sum(u.capacity for row in self.rows.values() for u in row.values() if u.free)

    def area(self, capacity: Mapping[str, float]) -> float:
        """Share of the device some resources are, all kinds alike"""
        return sum(count / self.total[name] for name, count in capacity.items()
                   if self.total.get(name))

    def _spans(self) -> Iterator[range]:
        """Rows next to each other, in one super logic region"""
        for start in sorted(self.rows):
            stop = start
            while stop in self.rows and self.slrs[stop] == self.slrs[start]:
                stop += 1
                yield range(start, stop)

    def candidates(self, request: Request) -> list[Region]:
        """Smallest regions holding a partition, the best first

        That is close to the clock region asked for, in one piece, on few
        clock regions, then small.
        """
        needs = request.needs
        near = self.clock_regions[request.near] if request.near else None
        names = {place: name for name, place in self.clock_regions.items()}
        found = []
        positions = sorted({p for row in self.rows.values() for p in row})
        for rows in self._spans():
            stacks = [[self.rows[r].get(p) for r in rows] for p in positions]
            free = [all(u is not None and u.free for u in stack) for stack in stacks]
            capacity = [_sum(u.capacity for u in stack) if ok else {}
                        for stack, ok in zip(stacks, free)]
            # Units with other units of the device below and above
            edges = [[stack[i].capacity if ok and p in self.rows.get(row, {}) else {}
                      for i, row in ((0, rows.start - 1), (-1, rows.stop))]
                     for p, stack, ok in zip(positions, stacks, free)]
            for first in range(len(positions)):
                if not free[first]:
                    continue
                total: dict[str, float] = {}
                ends: list[dict[str, float]] = [{}, {}]
                for last in range(first, len(positions)):
                    total = _sum([total, capacity[last]])
                    ends = [_sum(e) for e in zip(ends, edges[last])]
                    margin = self._margin(total)
                    kept = _sum([total, *({n: -c * margin / CLOCK_REGION_CLBS
                                           for n, c in end.items()} for end in ends)])
                    if free[last] and not shortages(needs, kept):
                        break
                else:
                    break
                window = [i for i in range(first, last + 1) if free[i]]
                places = {u.clock_region for i in window for u in stacks[i]}
                distance = max(abs(x - near[0]) + abs(y - near[1])
                               for x, y in places) if near else 0
                runs = _runs(window)
                margins = [margin if end else 0 for end in ends]
                region = Region(
                    [r for run in runs for r in _ranges((stacks[i] for i in run), *margins)],
                    kept, [names[p] for p in sorted(places)], rows, first, last, distance)
                found.append(((distance, len(runs), len(places), self.area(total),
                               rows.start, first), region))
        return [region for _, region in sorted(found, key=lambda f: f[0])]

    def _margin(self, capacity: Mapping[str, float]) -> int:
        """CLBs to leave between a region and the next clock region"""
        if self.whole_clock_regions:
            return 0
        return MARGIN_URAM if capacity.get("urams") else MARGIN

    def apart_first(self, regions: list[Region], chosen: list[Region]) -> Iterator[Region]:
        """Regions in order, but at the same distance of the clock region
        asked for, those touching none of the chosen ones first

        Those which stop short of clock regions never touch.
        """
        for _, group in groupby(regions, key=lambda r: r.distance):
            touching = []
            for region in group:
                if self.whole_clock_regions and any(map(region.touches, chosen)):
                    touching.append(region)
                else:
                    yield region
            yield from touching


def _runs(numbers: list[int]) -> list[list[int]]:
    """Split where numbers do not follow each other"""
    runs: list[list[int]] = []
    for number in numbers:
        if runs and runs[-1][-1] == number - 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    return runs


def _ranges(stacks, below: int, above: int) -> list[str]:
    """Site ranges of units next to each other, one per type of site,
    without some CLBs at the bottom and at the top"""
    corners: dict[str, tuple[int, int, int, int]] = {}
    heights: dict[str, int] = {}
    for unit in (u for stack in stacks for u in stack):
        for column in unit.columns:
            kind, x = re.fullmatch(r"(.*)_X(\d+)", column.prefix).groups()
            x0, y0, x1, y1 = corners.get(kind, (int(x), column.first, int(x), column.last))
            corners[kind] = (min(x0, int(x)), min(y0, column.first),
                             max(x1, int(x)), max(y1, column.last))
            heights[kind] = column.last + 1 - column.first
    for kind, (x0, y0, x1, y1) in list(corners.items()):
        y0 += heights[kind] * below // CLOCK_REGION_CLBS
        y1 -= heights[kind] * above // CLOCK_REGION_CLBS
        corners[kind] = x0, y0, x1, y1
        if kind == "RAMB36":
            corners["RAMB18"] = x0, 2 * y0, x1, 2 * y1 + 1
    order = ("SLICE", "DSP", "RAMB36", "RAMB18", "URAM")
    return [f"{kind}_X{x0}Y{y0}:{kind}_X{x1}Y{y1}" for kind, (x0, y0, x1, y1)
            in sorted(corners.items(),
                      key=lambda c: next(i for i, k in enumerate(order) if c[0].startswith(k)))]


def regions_find(device: Device, requests: list[Request], static: Mapping[str, float],
                 part: Mapping[str, float]) -> dict[str, Region]:
    """Regions of partitions, apart from each other

    Args:
        device: Map of the device
        requests: The partitions
        static: What the static design uses, which must fit in the rest
        part: What the part has

    Raises:
        RegionError: If there is no room
    """
    if not device.total.get("luts"):
        raise RegionError("gbs cannot read the resources of this device: give a 'region'")
    everything = ("; ".join(f"{r.name} ({amounts(r.size)})" for r in requests)
                  + f" along with the static design ({amounts(static)})")
    lacking = shortages(_sum([static, *(r.size for r in requests)]), part)
    if lacking:
        raise RegionError(f"the part is too small for partitions {everything}: they need "
                          + "; ".join(lacking))
    choices = {}
    for request in requests:
        if request.near and request.near not in device.clock_regions:
            raise RegionError(f"partition '{request.name}': no clock region {request.near}, "
                              f"the device has {', '.join(sorted(device.clock_regions))}")
        choices[request.name] = device.candidates(request)
        if not choices[request.name]:
            asked = f"partition '{request.name}': no region for {amounts(request.size)}"
            lacking = shortages(request.needs, device.usable)
            if lacking:
                raise RegionError(f"{asked}: with room to place and route it needs "
                                  + "; ".join(lacking) + " that partitions may use")
            raise RegionError(f"{asked} in one super logic region")

    # Those told where to go, then the largest: the others go around
    order = sorted(requests, key=lambda r: (not r.near, -device.area(r.needs)))
    static_needs = {name: count / FILL.get(name, 1) for name, count in static.items()}
    steps = 0

    def place(chosen: list[Region]) -> list[Region] | None:
        nonlocal steps
        left = dict(device.total)
        for region in chosen:
            for name, count in region.capacity.items():
                left[name] -= count
        if shortages(static_needs, left):
            return None
        if len(chosen) == len(order):
            return chosen
        for region in device.apart_first(choices[order[len(chosen)].name], chosen):
            steps += 1
            if steps > SEARCH_LIMIT:
                return None
            if all(region.clear_of(other) for other in chosen):
                result = place([*chosen, region])
                if result is not None:
                    return result
        return None

    chosen = place([])
    if chosen is None and steps > SEARCH_LIMIT:
        raise RegionError(f"none found for partitions {everything} in {SEARCH_LIMIT} tries: "
                          f"give a 'near' or a 'region' to some")
    if chosen is None:
        raise RegionError(
            f"no room for partitions {everything}: ask for less, or give a 'region' to some")
    return {request.name: region for request, region in zip(order, chosen)}
