"""Conversion settings, one object instead of a long argument list."""

from dataclasses import dataclass

import numpy as np


@dataclass
class Options:
    width_cm: float
    height_cm: float
    # pixel grid: reed / density = points per 10 cm across (tarak) / rows per 10 cm along (atkı)
    reed: float | None = None
    density: float | None = None
    # yarn colors: fixed palette (uint8 (K, 3)) or up to `colors` auto colors
    colors: int = 8
    palette: np.ndarray | None = None
    merge: float = 6.0           # delta E below which auto colors are merged
    # vote and cleanup
    sharpen: float = 1.0         # the coverage against its 3 x 3 mean (vote.sharpen); 0 = plain area vote
    min_area: int = 2            # pixels; smaller areas take the surrounding color (0 / 1 = off)
    # symmetry
    symmetry: str = "auto"       # auto / none / lr / tb / both
    average: bool = True         # False (--no-average): decide every axis from the kept half only
    piece: str | None = None     # the image is this half/quarter (t/b/l/r/tl/tr/bl/br, in its own
                                 # orientation) of a mirror-symmetric design: mirrored into the
                                 # full image, its axis (axes) at the centre, copy-only; `symmetry`
                                 # must stay "auto"
    pad: int | None = None       # pixels converted beyond a copy-only axis; None = symmetry.PAD_PX
    # size: fit the image into width x height by stretching it (up to 10%);
    # otherwise the width is kept and the height follows the image ratio
    stretch: bool = False
    # output
    fmt: str = "bmp"             # bmp / tiff
    part: bool = False           # write only the kept part (<name>_part.png + .json), no mirroring
    debug_dir: str | None = None
