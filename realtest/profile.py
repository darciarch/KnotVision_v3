"""Time one conversion step by step, with the peak RSS after every step.

python -m realtest.profile IMAGE --width 200 --height 300 --reed 397 --density 500 [flags]
    [--depth N] [--cprofile N]

Takes the converter's flags (`img2texcelle.cli`); --palette may also name a
<name>_palette.txt. The source is not moved and nothing is kept: the output
goes to a temporary folder. Every function of the img2texcelle modules is
wrapped with a timer wherever it is looked up, so the table is a call tree:
seconds (all calls together), share of the conversion, calls, and the
process's peak RSS when that step last returned (the peak is reached in the
first step whose value is the final one). `(self)` is a step's time outside
the timed functions it calls; steps under MIN_SECONDS are left out.
--depth limits the tree (default 3), and
--cprofile N also prints the N functions with the most own time from
cProfile (its overhead slows the run down).

Run it alone: other processes share the memory bandwidth (see CLAUDE.md).
"""

import argparse
import cProfile
import functools
import inspect
import io
import os
import pstats
import resource
import sys
import tempfile
import time
from pathlib import Path

from img2texcelle import cleanup, color, grid, output, pipeline, symmetry, unmix, vote
from img2texcelle.cli import build_parser, make_options

from .golden import read_palette_txt

MODULES = (pipeline, vote, unmix, color, symmetry, cleanup, grid, output)
MIN_SECONDS = 0.01  # shorter steps are left out of the table (their time is in "(self)")


def peak_rss_gb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 ** 2  # kB on Linux


class Tree:
    """Inclusive seconds, calls and peak RSS per call path."""

    def __init__(self):
        self.stack = []
        self.nodes = {}  # path -> [seconds, calls, peak RSS GB]

    def wrap(self, name, fn):
        @functools.wraps(fn)
        def timed(*args, **kwargs):
            self.stack.append(name)
            path = tuple(self.stack)
            t = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                node = self.nodes.setdefault(path, [0.0, 0, 0.0])
                node[0] += time.perf_counter() - t
                node[1] += 1
                node[2] = peak_rss_gb()
                self.stack.pop()
        return timed

    def table(self, depth):
        root = ("pipeline.convert",)
        total = self.nodes[root][0]
        lines = [f"{'step':<48} {'s':>7} {'%':>6} {'calls':>6} {'peak GB':>8}"]

        def show(path):
            s, calls, rss = self.nodes[path]
            name = "  " * (len(path) - 1) + path[-1]
            lines.append(f"{name:<48} {s:7.2f} {100 * s / total:6.1f} {calls:6d} {rss:8.2f}")
            kids = sorted((p for p in self.nodes if len(p) == len(path) + 1 and p[:-1] == path),
                          key=lambda p: -self.nodes[p][0])
            if len(path) >= depth or not kids:
                return
            for kid in kids:
                if self.nodes[kid][0] >= MIN_SECONDS:
                    show(kid)
            own = s - sum(self.nodes[k][0] for k in kids)
            lines.append(f"{'  ' * len(path) + '(self)':<48} {own:7.2f} {100 * own / total:6.1f}")

        show(root)
        return "\n".join(lines)


def instrument(tree):
    """Wrap every img2texcelle function in the pipeline's modules, in every
    namespace that looks it up (the same wrapper for the same function)."""
    wrapped = {}
    for m in MODULES:
        for name, obj in list(vars(m).items()):
            if not (inspect.isfunction(obj) and obj.__module__.startswith("img2texcelle.")):
                continue
            if obj not in wrapped:
                wrapped[obj] = tree.wrap(f"{obj.__module__.split('.')[-1]}.{obj.__name__}", obj)
            setattr(m, name, wrapped[obj])


def main(argv=None):
    p = build_parser()
    p.prog = "python -m realtest.profile"
    p.description = "Time one conversion step by step (nothing is written or moved)."
    p.add_argument("--depth", type=int, default=3, help="levels of the call tree (default 3)")
    p.add_argument("--cprofile", type=int, default=0, metavar="N",
                   help="also print the N functions with the most own time (cProfile)")
    a = p.parse_args(argv)
    if a.palette and os.path.isfile(a.palette):
        a.palette = ",".join(f"#{r:02X}{g:02X}{b:02X}" for r, g, b in
                             read_palette_txt(a.palette).tolist())
    a.debug_dir = None
    opts = make_options(p, a)
    tree = Tree()
    instrument(tree)
    prof = cProfile.Profile() if a.cprofile else None
    with tempfile.TemporaryDirectory() as tmp:
        dst = os.path.join(tmp, Path(a.src).stem + ("_part.png" if opts.part else f".{opts.fmt}"))
        t = time.monotonic()
        if prof:
            prof.enable()
        pipeline.convert(a.src, dst, opts)
        if prof:
            prof.disable()
        wall = time.monotonic() - t
    print(f"\n{' '.join(argv if argv is not None else sys.argv[1:])}")
    print(tree.table(a.depth))
    print(f"\nconvert: {wall:.1f} s, peak RSS {peak_rss_gb():.2f} GB")
    if prof:
        out = io.StringIO()
        pstats.Stats(prof, stream=out).sort_stats("tottime").print_stats(a.cprofile)
        print(out.getvalue())


if __name__ == "__main__":
    main()
