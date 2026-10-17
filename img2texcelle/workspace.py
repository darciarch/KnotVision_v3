"""Where a run lives: one folder per image under data/ holds the image and
everything made from it (conversions, split parts, gen outputs).

`home_dir` finds that folder: a source already in a folder under data/ (any
depth, e.g. data/<name>/<name>_bl.png) stays where it is and its outputs go
next to it; any other source (loose in data/ or outside it) gets
data/<name>/ (name = the file name without extension) and is moved there
by `move_source`, only once the work succeeded, so a failed run leaves the
source where it was.

`prepare_run` does this for a conversion and picks the output names:
<name>.tiff / <name>.bmp (or, with --part, <name>_part.png +
<name>_part.json) plus <name>_palette.txt, or the next free <name>_2,
<name>_3, ... when those exist, so nothing is ever overwritten.
`finish_run` then moves the source.
"""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .output import FORMATS, PART_SUFFIX, palette_txt_path, part_json_path


def project_root():
    """The directory holding pyproject.toml (parent of this package)."""
    return Path(__file__).resolve().parents[1]


def data_dir(root=None):
    """<root>/data (default root: `project_root`)."""
    return (Path(root) if root else project_root()) / "data"


@dataclass
class RunPaths:
    run_dir: Path      # data/<name>/
    source: Path       # the source image where it is now
    image: Path        # output tiff/bmp (or _part.png)
    palette_txt: Path  # output palette text

    @property
    def part_json(self):
        """The JSON next to a _part.png output."""
        return Path(part_json_path(str(self.image)))

    @property
    def source_target(self):
        """Where the source image lives after `finish_run`."""
        return self.run_dir / self.source.name


def home_dir(src, root=None):
    """(folder, resolved src) for image file `src`: its own folder when that
    is under <root>/data (root: `data_dir`), else data/<stem>/; an error when
    the source would be moved onto a different file of the same name."""
    src = Path(src).resolve()
    if not src.is_file():
        raise SystemExit(f"ERROR: source image not found: {src}")
    data = (Path(root) if root else data_dir()).resolve()
    if src.parent != data and src.parent.is_relative_to(data):
        return src.parent, src
    run_dir = data / src.stem
    target = run_dir / src.name
    if target.exists():
        raise SystemExit(f"ERROR: {target} already exists; remove it or rename the source")
    return run_dir, src


def move_source(src, run_dir):
    """Create run_dir and move `src` into it unless it is there already.
    Returns the source's path afterwards and whether it was moved."""
    run_dir.mkdir(parents=True, exist_ok=True)
    if src.parent == run_dir:
        return src, False
    target = run_dir / src.name
    shutil.move(str(src), str(target))
    return target, True


def next_free_name(run_dir, stem, fmt):
    """First (image, palette_txt) pair under run_dir that does not exist yet;
    `fmt` is tiff / bmp / part (<stem>[_N]_part.png)."""
    ext = PART_SUFFIX if fmt == "part" else FORMATS[fmt][0]
    i = 1
    while True:
        base = stem if i == 1 else f"{stem}_{i}"
        image = run_dir / (base + ext)
        txt = Path(palette_txt_path(str(image)))
        if not image.exists() and not txt.exists():
            return image, txt
        i += 1


def prepare_run(src, fmt, root=None):
    """Create the source's folder (`home_dir`) and pick output names in it."""
    run_dir, src = home_dir(src, root)
    run_dir.mkdir(parents=True, exist_ok=True)
    image, txt = next_free_name(run_dir, src.stem, fmt)
    return RunPaths(run_dir, src, image, txt)


def finish_run(paths):
    """Move the source image into the run folder. Returns True if it was moved."""
    return move_source(paths.source, paths.run_dir)[1]


def discard_run(paths):
    """After a failed conversion: remove the run folder if it is empty."""
    try:
        os.rmdir(paths.run_dir)
    except OSError:
        pass
