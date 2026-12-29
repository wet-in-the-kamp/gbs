"""A small chip, as the Fitter reports it to the region search of Quartus

Two sectors side by side, 24 columns of 32 rows each. Every 8 columns: 5
of logic, one of memory, one of DSP, and one with nothing.
"""

from gbs.builtin.quartus.dfx_region import BAND

SIZE = (48, 32)
KINDS = "LLLMLLD."
# ALMs, M20Ks and DSP blocks of 4 rows of a column
CELL = {"L": (40, 0, 0), "M": (0, 4, 0), "D": (0, 0, 2), ".": (0, 0, 0)}
# What the half of the chip shared by the regions of the probe has
SHARED = (4800, 96, 48)


def fitter_report(size=SIZE, names=6):
    """Fitter report of the probe, `names` regions per table"""
    width, height = size
    cells = [(x, y) for x in range(width) for y in range(0, height, BAND)]
    lines = []
    for i in range(0, len(cells), names):
        table = cells[i:i + names]
        lines += ["+---+", "; Logic Lock Region Usage Summary ;",
                  "; Statistic ; " + " ; ".join(f"cell_{x}_{y}" for x, y in table) + " ;"]
        for kind, label in enumerate(("ALMs needed [=A-B+C]", "M20Ks",
                                      "DSP Blocks needed [=A-B]")):
            lines.append(f"; {label} ; " + " ; ".join(
                f"0 / {SHARED[kind] + CELL[KINDS[x % 8]][kind]:,} ( 0 % )" for x, _ in table)
                + " ;")
    lines += [
        "; -- Clock Region Size (in Sectors) ; 2 x 1 (2 total) ;",
        f"; -- Clock Region Bounding Box ; (0, 0) to ({width - 1}, {height - 1}) ;"]
    return "\n".join(lines) + "\n"
