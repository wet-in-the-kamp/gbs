"""Search of the region of a DFX partition from its size"""

import pytest

from gbs.builtin.vivado import dfx_region
from gbs.builtin.vivado.dfx_region import (
    Device, RegionError, Request, amounts, regions_find, shortages, utilization_parse,
)

PART = {"luts": 1e6, "registers": 1e6, "lutrams": 1e6, "dsps": 1e6, "brams": 1e6}

# Units of a row, left to right. A CLB has 480 LUTs. The first is next to
# the processor and the sixth to an I/O bank: not for modules.
#   unit   0  1  2  3  4  5  6  7  8
#   CLBs   1  2  1  1  2  1  2  1  2
#   with      M  B  D  M     M  B  M     (LUT RAM, block RAM, DSP)
LAYOUT = [("L", None, 0), ("ML", None, 1), ("L", "RAMB36", 1), ("L", "DSP48E2", 1),
          ("ML", None, 1), ("L", None, 0), ("ML", None, 1), ("L", "RAMB36", 1),
          ("ML", None, 1)]


def device_text(rows=2, columns=1, slrs=None, taken=(), family="ultrascale", gaps=(),
                memory="RAMB36"):
    """Map of a device whose clock regions are all alike"""
    lines = [f"family {family}", "bels 8 16"]
    for row in range(rows):
        for column in range(columns):
            region = f"X{column}Y{row}"
            lines.append(f"region {region} {column} {row} {slrs[row] if slrs else 0}")
            tile, counts = 100 * column, {"SLICE": 12 * column, "RAMB36": 2 * column,
                                          "URAM288": 2 * column,
                                          "DSP48E2": column}
            for index, (slices, hard, free) in enumerate(LAYOUT):
                free = int(free and (region, index) not in taken)
                unit = f"U{index}"
                for kind in slices:
                    lines.append(f"column {region} SLICE{kind} SLICE_X{counts['SLICE']} "
                                 f"{60 * row} {60 * row + 59} 60 {tile} {unit} {free}")
                    counts["SLICE"] += 1
                    tile += 1
                if hard:
                    hard = memory if hard == "RAMB36" else hard
                    height = {"RAMB36": 12, "URAM288": 16}.get(hard, 24)
                    site = "RAMBFIFO36" if hard == "RAMB36" else hard
                    lines.append(f"column {region} {site} {hard}_X{counts[hard]} "
                                 f"{height * row} {height * row + height - 1} {height} "
                                 f"{tile} {unit} {free}")
                    counts[hard] += 1
                    tile += 1
    lines += [f"gap {region} {tile}" for region, tile in gaps]
    return "\n".join(lines) + "\n"


def find(*requests, static=None, part=PART, **kwargs):
    return regions_find(Device.parse(device_text(**kwargs)), list(requests), static or {}, part)


def test_smallest_region_with_every_type_of_site():
    region = find(Request("a", {"luts": 700, "dsps": 20, "brams": 8}), rows=1)["a"]

    assert region.ranges == [
        "SLICE_X1Y0:SLICE_X4Y59", "DSP48E2_X0Y0:DSP48E2_X0Y23",
        "RAMB36_X0Y0:RAMB36_X0Y11", "RAMB18_X0Y0:RAMB18_X0Y23"]
    assert region.capacity == {"luts": 1920, "registers": 3840, "lutrams": 480,
                               "brams": 12, "dsps": 24}
    assert region.clock_regions == ["X0Y0"]


def test_room_is_left_to_place_and_route():
    # 960 LUTs in the two CLBs of a unit
    assert find(Request("a", {"luts": 720}), rows=1)["a"].capacity["luts"] == 960
    assert find(Request("a", {"luts": 721}), rows=1)["a"].capacity["luts"] > 960
    # DSPs and memories may all be used
    assert find(Request("a", {"dsps": 24}), rows=1)["a"].capacity["dsps"] == 24


def test_ultrascale_stops_short_of_other_clock_regions():
    """Not of the edges of the device"""
    size = {"dsps": 20, "brams": 8}
    region = {row: find(Request("a", size, f"X0Y{row}"), rows=3)["a"] for row in range(3)}

    assert region[0].ranges == ["SLICE_X3Y0:SLICE_X4Y54", "DSP48E2_X0Y0:DSP48E2_X0Y21",
                                "RAMB36_X0Y0:RAMB36_X0Y10", "RAMB18_X0Y0:RAMB18_X0Y21"]
    assert region[1].ranges == ["SLICE_X3Y65:SLICE_X4Y114", "DSP48E2_X0Y26:DSP48E2_X0Y45",
                                "RAMB36_X0Y13:RAMB36_X0Y22", "RAMB18_X0Y26:RAMB18_X0Y45"]
    assert region[2].ranges == ["SLICE_X3Y125:SLICE_X4Y179", "DSP48E2_X0Y50:DSP48E2_X0Y71",
                                "RAMB36_X0Y25:RAMB36_X0Y35", "RAMB18_X0Y50:RAMB18_X0Y71"]
    assert region[1].capacity == {"luts": 800, "registers": 1600, "brams": 10, "dsps": 20}


def test_what_is_left_out_counts():
    """22 DSPs of a column between two clock regions: not in one"""
    assert find(Request("a", {"dsps": 22}, "X0Y0"), rows=3)["a"].clock_regions == ["X0Y0"]
    assert find(Request("a", {"dsps": 22}, "X0Y1"), rows=3)["a"].clock_regions != ["X0Y1"]


def test_urams_are_not_cut():
    region = find(Request("a", {"urams": 8}, "X0Y1"), rows=3, memory="URAM288",
                  part={**PART, "urams": 1e6})["a"]
    assert region.ranges == ["SLICE_X3Y75:SLICE_X3Y104", "URAM288_X0Y20:URAM288_X0Y27"]


def test_7_series_has_whole_clock_regions():
    region = find(Request("a", {"dsps": 24}, "X0Y1"), rows=3, family="7series")["a"]
    assert region.ranges == ["SLICE_X4Y60:SLICE_X4Y119", "DSP48E2_X0Y24:DSP48E2_X0Y47"]


def test_7_series_regions_do_not_touch():
    """Unless they would be further from where they are asked"""
    def place(near):
        # There is room for one per clock region
        size = {"luts": 1900}
        return list(find(Request("a", size, near), Request("b", size, near),
                         rows=3, family="7series").values())

    assert [r.clock_regions for r in place("")] == [["X0Y0"], ["X0Y2"]]
    assert [r.distance for r in place("X0Y1")] == [0, 1]


def test_one_piece_is_better_than_one_clock_region():
    """With columns of something else in between, the region is higher"""
    def place(gaps):
        # Twice the tile columns, to have some in between
        lines = [line.split() for line in device_text(
            family="7series", gaps=[(f"X0Y{row}", tile) for row in (0, 1) for tile in gaps],
        ).splitlines()]
        for fields in lines:
            if fields[0] == "column":
                fields[7] = str(2 * int(fields[7]))
        return regions_find(Device.parse("\n".join(map(" ".join, lines))),
                            [Request("a", {"luts": 1000})], {}, PART)["a"]

    assert place([]).clock_regions == ["X0Y0"]
    region = place([5, 13, 23, 27])
    assert region.clock_regions == ["X0Y0", "X0Y1"]
    assert len([r for r in region.ranges if r.startswith("SLICE")]) == 1


def test_a_region_can_hold_small_memories():
    """Unless told there are none"""
    # Around unit 2, which has none
    taken = [(r, 1) for r in ("X0Y0", "X0Y1")]
    size = {"luts": 300, "brams": 1}
    assert "lutrams" in find(Request("a", size), taken=taken)["a"].capacity
    assert "lutrams" not in find(Request("a", {**size, "lutrams": 0}), taken=taken)["a"].capacity


def test_near():
    assert find(Request("a", {"luts": 600}, "X1Y1"),
                rows=3, columns=2)["a"].clock_regions == ["X1Y1"]


def test_near_may_not_have_enough():
    """What it lacks is next to it"""
    region = find(Request("a", {"dsps": 40}, "X0Y1"), rows=3)["a"]
    assert "X0Y1" in region.clock_regions and len(region.clock_regions) == 2


def test_near_must_exist():
    with pytest.raises(RegionError, match="no clock region X7Y7, the device has X0Y0, X0Y1"):
        find(Request("a", {"luts": 1}, "X7Y7"))


def test_region_goes_around_units_modules_cannot_have():
    region = find(Request("a", {"luts": 3000}), rows=1)["a"]

    # SLICE_X7 is next to the I/O bank
    slices = [r for r in region.ranges if r.startswith("SLICE")]
    assert len(slices) == 2
    for item in slices:
        first, last = (int(s.split("_X")[1].split("Y")[0]) for s in item.split(":"))
        assert not first <= 7 <= last


def test_fixed_cells_of_the_static_design_are_avoided():
    taken = [("X0Y0", i) for i in range(1, 9)]
    assert find(Request("a", {"luts": 700}), taken=taken)["a"].clock_regions == ["X0Y1"]


def test_regions_are_apart():
    regions = find(*(Request(n, {"luts": 700}, "X0Y0") for n in "abc"))

    placed = list(regions.values())
    assert set(regions) == set("abc")
    for i, region in enumerate(placed):
        assert all(region.clear_of(other) for other in placed[i + 1:])


def test_an_earlier_choice_is_reconsidered():
    """The first partition leaves the place it would have to the other"""
    regions = find(Request("free", {"luts": 700, "dsps": 1}), Request("held", {"dsps": 22}, "X0Y0"))
    assert regions["held"].clock_regions == ["X0Y0"]
    assert regions["free"].clock_regions == ["X0Y1"]


def test_a_region_stays_in_one_super_logic_region():
    with pytest.raises(RegionError, match="in one super logic region"):
        find(Request("a", {"dsps": 48}), slrs="01")
    assert len(find(Request("a", {"dsps": 48}), slrs="00")["a"].clock_regions) == 2


def test_not_enough_for_a_partition():
    with pytest.raises(RegionError, match="'a': no region for 60 dsps: .* 60 dsps, there are 48"):
        find(Request("a", {"dsps": 60}))


def test_not_enough_for_all_partitions():
    with pytest.raises(RegionError, match="no room for partitions a .*; b .*static design"):
        find(Request("a", {"dsps": 24}), Request("b", {"dsps": 24}), rows=1)


def test_giving_up_is_not_no_room(monkeypatch):
    monkeypatch.setattr(dfx_region, "SEARCH_LIMIT", 1)
    with pytest.raises(RegionError, match="none found .* in 1 tries: give a 'near'"):
        find(Request("a", {"dsps": 24}), Request("b", {"dsps": 24}))


def test_device_that_cannot_be_read():
    with pytest.raises(RegionError, match="cannot read the resources of this device"):
        regions_find(Device.parse("bels 0 0\nregion X0Y0 0 0 0\n"),
                     [Request("a", {"luts": 1})], {}, PART)


def test_static_design_keeps_what_it_needs():
    with pytest.raises(RegionError, match="static design"):
        find(Request("a", {"dsps": 24}), static={"dsps": 1}, rows=1)
    with pytest.raises(RegionError, match="static design"):
        find(Request("a", {"luts": 2000}), static={"luts": 3000}, rows=1)


def test_part_smaller_than_its_die():
    """Some parts are sold with less than the device has"""
    with pytest.raises(RegionError, match="part is too small.* 30 dsps, there are 24"):
        find(Request("a", {"dsps": 20}), static={"dsps": 10}, part={**PART, "dsps": 24})


REPORT = """\
1. CLB Logic
+----------------------------+------+-------+------------+-----------+-------+
|          Site Type         | Used | Fixed | Prohibited | Available | Util% |
+----------------------------+------+-------+------------+-----------+-------+
| CLB LUTs*                  | 5754 |     0 |          0 |     47232 | 12.18 |
|   LUT as Logic             | 5448 |     0 |          0 |     47232 | 11.53 |
|   LUT as Memory            |  306 |     0 |          0 |     28800 |  1.06 |
| CLB Registers              | 5604 |     0 |          0 |     94464 |  5.93 |
| Block RAM Tile    |  8.5 |     0 |          0 |       150 |  5.67 |
| DSPs           |    4 |     0 |          0 |       240 |  1.67 |
"""

PBLOCK_REPORT = """\
|        Site Type        | Parent | Child | Non-Assigned | Used | Fixed | Prohibited | Available | Util% |
| CLB LUTs                |    279 |     0 |            0 |  279 |     0 |        160 |      4640 |  6.01 |
| Block RAM Tile |      0 |     0 |            0 |    0 |     0 |          0 |        12 |  0.00 |
"""


def test_utilization():
    used, available = utilization_parse(REPORT)
    assert used == {"luts": 5754, "lutrams": 306, "registers": 5604, "brams": 8.5, "dsps": 4}
    assert available["luts"] == 47232 and available["dsps"] == 240


def test_utilization_of_a_pblock():
    used, available = utilization_parse(PBLOCK_REPORT)
    assert used == {"luts": 279, "brams": 0}
    assert available == {"luts": 4640, "brams": 12}


def test_utilization_of_7_series():
    used, available = utilization_parse(
        "| Slice LUTs*  | 10 | 0 | 0 | 53200 | 0.02 |\n| Slice Registers | 20 | 0 | 0 | 106400 | 0.02 |\n")
    assert used == {"luts": 10, "registers": 20}
    assert available == {"luts": 53200, "registers": 106400}


def test_words():
    assert amounts({"luts": 3000, "dsps": 0, "brams": 1.5}) == "3000 luts, 1.5 brams"
    assert shortages({"luts": 5, "dsps": 3}, {"luts": 5}) == ["3 dsps, there are 0"]
