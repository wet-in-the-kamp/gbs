"""Tests for the search of partition regions of the Quartus backend

The chip is made up, see `quartus_chip`.
"""

import json

import pytest
from .quartus_chip import SIZE, fitter_report

from gbs.builtin.quartus.dfx_region import (
    ChipMap, bounds_parse, probe_files, regions_find,
)
from gbs.builtin.vivado.dfx_region import RegionError, Request


@pytest.fixture(scope="module")
def chip():
    return ChipMap.parse(fitter_report(), SIZE)


def corners(region):
    return region.left, region.bottom, region.right, region.top


def test_map(chip):
    # 6 groups of 8 columns, 8 bands: 5 columns of 40 ALMs, 4 M20Ks, 2 DSPs
    assert chip.total == {"luts": 19200, "registers": 38400, "brams": 192, "dsps": 96}
    assert chip.sectors == {(0, 0): (range(0, 24), range(0, 32)),
                            (1, 0): (range(24, 48), range(0, 32))}
    assert ChipMap.from_json(json.loads(json.dumps(chip.to_json()))) == chip


@pytest.mark.parametrize("report", ["", fitter_report((40, 32)),
                                    fitter_report().replace("Bounding", "")])
def test_map_unreadable(report):
    with pytest.raises(RegionError, match="give a 'region'"):
        ChipMap.parse(report, SIZE)


def test_bounds():
    message = ('Error (18588): "cell_0_0" is constrained to the placement region (9, 9) to '
               '(9, 9) that is outside the chip bounds of (0, 0) to (121, 53)')
    assert bounds_parse(message) == (122, 54)
    with pytest.raises(RegionError, match="(?s)size of the chip.*no license"):
        bounds_parse("Error: no license")


def test_probe():
    first = probe_files("PART", None)["device_map.qsf"]
    assert first.count("REGION_NAME") == 1 and "X99999" in first

    files = probe_files("PART", (10, 6))
    qsf = files["device_map.qsf"]
    # Two bands, the last one cut at the edge of the chip
    assert qsf.count("REGION_NAME") == 20
    assert 'PLACE_REGION "X5 Y0 X9 Y5; X0 Y4 X0 Y5" -to "g[1].u"' in qsf
    assert 'PLACE_REGION "X0 Y0 X4 Y5; X9 Y0 X9 Y3" -to "g[18].u"' in qsf
    assert "i < 20" in files["device_map.v"]


@pytest.mark.parametrize("size", [
    {"luts": 300}, {"registers": 3000}, {"luts": 1000, "brams": 6, "dsps": 4}])
def test_region_holds_the_size_inside_a_sector(chip, size):
    region = regions_find(chip, [Request("p", size)])["p"]

    assert all(region.capacity[name] >= count for name, count in size.items())
    assert len(region.sectors) == 1
    columns, rows = chip.sectors[next(iter(region.sectors))]
    # The routing region, one unit larger, is one unit inside
    assert columns.start + 2 <= region.left and region.right <= columns.stop - 3
    assert rows.start + 2 <= region.bottom and region.top <= rows.stop - 3


def test_dsp_blocks_are_whole(chip):
    # Columns 6 and 7 of each 8 are one DSP block
    regions = [r for size in ({"luts": 300}, {"luts": 900}, {"dsps": 5}, {"brams": 9})
               for r in chip.candidates(Request("p", size))]
    assert len(regions) > 50
    for region in regions:
        for left, right in ((region.left, region.right), (region.left - 1, region.right + 1)):
            assert left % 8 != 7 and right % 8 != 6


def test_region_spans_sectors_when_it_must(chip):
    region = regions_find(chip, [Request("p", {"luts": 7000})])["p"]
    assert region.sectors == {(0, 0), (1, 0)}


def test_near(chip):
    assert regions_find(chip, [Request("p", {"luts": 300})])["p"].sectors == {(0, 0)}
    assert regions_find(chip, [Request("p", {"luts": 300}, "X1Y0")])["p"].sectors == {(1, 0)}


def test_partitions_of_a_half_sector_are_on_other_rows(chip):
    low, high = sorted(regions_find(chip, [
        Request("a", {"luts": 1400}, "X1Y0"), Request("b", {"luts": 1400}, "X1Y0")]).values(),
        key=lambda r: r.bottom)
    assert low.sectors == high.sectors == {(1, 0)}
    # Their routing regions, one unit larger, don't meet
    assert low.top + 1 < high.bottom - 1


def test_partitions_of_other_halves_may_be_side_by_side(chip):
    # The middle of the second sector is column 36
    left, right = chip.region((26, 8, 31, 11)), chip.region((40, 8, 45, 11))
    assert left.sectors == right.sectors
    assert left.clear_of(right) and right.clear_of(left)
    # Too close to the middle
    assert not chip.region((26, 8, 34, 11)).clear_of(right)
    assert not left.clear_of(chip.region((36, 8, 45, 11)))


def test_given_regions_are_avoided(chip):
    # In each sector, the rows a small partition would take
    taken = [chip.region((2, 0, 20, 17)), chip.region((26, 0, 44, 9))]
    region = regions_find(chip, [Request("p", {"luts": 300})], taken)["p"]
    assert all(region.clear_of(other) for other in taken)

    with pytest.raises(RegionError, match="no room for partitions p"):
        regions_find(chip, [Request("p", {"luts": 300})], [chip.region((0, 0, 47, 31))])


@pytest.mark.parametrize("request_, message", [
    (Request("p", {"luts": 19000}), "'p': no region for 19000 luts, the whole device has 19200"),
    (Request("p", {"luts": 3}, "X2Y0"), "no sector X2Y0, the device has X0Y0, X1Y0"),
    (Request("p", {"urams": 3}), "urams cannot be asked for with Quartus"),
    (Request("p", {"lutrams": 3}), "lutrams cannot be asked for with Quartus"),
])
def test_errors(chip, request_, message):
    with pytest.raises(RegionError, match=message):
        regions_find(chip, [request_])
