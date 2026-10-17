"""Golden outputs: every reference conversion, checked bit for bit.

python -m realtest.golden [--jobs N|auto] [--make] [--list] [CASE ...]
    (CASE: names or shell patterns, e.g. 'carpet-*'; default all)

A change that makes the pipeline faster must leave every output as it was.
The cases, each converted with `pipeline.convert()` directly (the source is
not moved); the references were made on 2026-10-17 (ramp unmix, sharpened
vote, min area 2):

  003-*       the real design's render (data/roundtrip/003_..._sample), whole
              image and --no-average, against its _ref_3 / _ref_noavg_3 BMP
  carpet-*    data/carpet_1_2/carpet_1_2.jpg (off-centre top/bottom axis) with
              --width 200 --height 300 --reed 39.7 --density 50 --format bmp
              and carpet_1_2_palette.txt: auto (left/right only), --symmetry
              both, both --no-average, both --stretch, lr --stretch, --piece bl
              (data/carpet_1_2/carpet_1_2_bl.png) and both
              --part (the part PNG + JSON, and the assembled BMP against the
              `both` reference), against data/carpet_1_2/ref2/
  musa2-*     data/musa2/musa2_gen_bl.png (a Gemini quarter) with --width 200
              --height 300 --reed 40 --density 50 --piece bl --format bmp:
              the auto palette (--colors 8) and musa2_gen_bl_palette.txt,
              against data/musa2/ref/
  realtest-*  the 8 runs of `realtest.run` (without the compare step) against
              the BMPs of data/realtest/20261017-1659_7073749-dirty/

Every case runs in its own process (--jobs as in `realtest.run`) and writes
to data/realtest/golden/<YYYYMMDD-HHMM>_<git short hash>/<case>/ (run.log
holds the console output); summary.txt has one line per case: identical, or
how many pixels differ. A missing reference is an error; `--make` converts
only the cases whose reference is missing and copies their output there
(with its palette text; a part: the PNG and its JSON), never overwriting.
"""

import argparse
import contextlib
import fnmatch
import json
import multiprocessing
import os
import resource
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from img2texcelle import Options, convert
from img2texcelle.assemble import assemble
from img2texcelle.color import read_palette_txt
from img2texcelle.output import palette_txt_path, part_json_path

from . import render
from .run import MODES, OUT_ROOT, THREAD_VARS, Tee, auto_jobs, git_stamp, run_options

RENDER_003 = "data/roundtrip/003_200X300_397X50_X_sample/003_200X300_397X50_X_render"
CARPET = "data/carpet_1_2/carpet_1_2"
CARPET_REF = "data/carpet_1_2/ref2/carpet_1_2"
MUSA2 = "data/musa2/musa2_gen_bl"
MUSA2_REF = "data/musa2/ref/musa2_gen_bl"
REALTEST_REF = "data/realtest/20261017-1659_7073749-dirty"
LOOM = {"width_cm": 200, "height_cm": 300, "reed": 39.7, "density": 50, "fmt": "bmp"}


@dataclass
class Case:
    name: str
    src: str
    ref: str                        # the reference output (a part case: the assembled BMP)
    options: dict = field(default_factory=dict)  # Options keywords, "palette" a palette file
    design: str | None = None       # realtest: the design BMP, Options from `run_options`
    mode: str | None = None
    part_ref: str | None = None     # --part: the reference part PNG (its JSON next to it)

    def make_options(self):
        if self.design:
            return run_options(render.read_design(self.design), self.mode)
        kw = dict(self.options)
        if "palette" in kw:
            kw["palette"] = read_palette_txt(kw["palette"])
        return Options(**kw)

    @property
    def refs(self):
        return [self.ref] + ([self.part_ref] if self.part_ref else [])


def cases():
    out = [
        Case("003", RENDER_003 + ".jpg", RENDER_003 + "_ref_3.bmp",
             {**LOOM, "palette": RENDER_003 + "_ref_palette.txt"}),
        Case("003-noavg", RENDER_003 + ".jpg", RENDER_003 + "_ref_noavg_3.bmp",
             {**LOOM, "palette": RENDER_003 + "_ref_palette.txt", "average": False}),
    ]
    carpet = {**LOOM, "palette": CARPET + "_palette.txt"}
    for name, kw in (("auto", {}),
                     ("both", {"symmetry": "both"}),
                     ("both-noavg", {"symmetry": "both", "average": False}),
                     ("both-stretch", {"symmetry": "both", "stretch": True}),
                     ("lr-stretch", {"symmetry": "lr", "stretch": True})):
        out.append(Case(f"carpet-{name}", CARPET + ".jpg",
                        f"{CARPET_REF}_{name.replace('-', '_')}.bmp", {**carpet, **kw}))
    out.append(Case("carpet-piece-bl", "data/carpet_1_2/carpet_1_2_bl.png",
                    CARPET_REF + "_piece_bl.bmp", {**carpet, "piece": "bl"}))
    out.append(Case("carpet-both-part", CARPET + ".jpg", CARPET_REF + "_both.bmp",
                    {**carpet, "symmetry": "both", "part": True},
                    part_ref=CARPET_REF + "_both_part.png"))
    musa2 = {**LOOM, "reed": 40, "density": 50, "piece": "bl"}
    out.append(Case("musa2-piece-bl-auto", MUSA2 + ".png", MUSA2_REF + "_auto.bmp",
                    {**musa2, "colors": 8}))
    out.append(Case("musa2-piece-bl-palette", MUSA2 + ".png", MUSA2_REF + "_palette.bmp",
                    {**musa2, "palette": MUSA2 + "_palette.txt"}))
    for path in render.design_paths():
        name = render.read_design(path).name
        for variant, (_, _, ext) in render.VARIANTS.items():
            for mode in MODES:
                out.append(Case(f"realtest-{name.split('_')[0]}-{variant}-{mode}",
                                os.path.join(render.RENDER_DIR, f"{name}_{variant}{ext}"),
                                os.path.join(REALTEST_REF, name, f"{variant}_{mode}",
                                             f"{name}_{variant}_{mode}.bmp"),
                                design=path, mode=mode))
    return out


def run_case(case, out_dir, echo):
    """Convert one case in a fresh process: {output, part, seconds, peak_rss_gb}."""
    os.makedirs(out_dir, exist_ok=True)
    opts = case.make_options()
    stem = Path(case.src).stem
    dst = os.path.join(out_dir, stem + ("_part.png" if opts.part else ".bmp"))
    with open(os.path.join(out_dir, "run.log"), "w") as log:
        tee = Tee(sys.__stdout__, log) if echo else log
        with contextlib.redirect_stdout(tee), contextlib.redirect_stderr(tee):
            print(f"== {case.name}: {case.src}", flush=True)
            t = time.monotonic()
            convert(case.src, dst, opts)
            output = str(assemble(dst, "bmp")[1]) if opts.part else dst
            seconds = time.monotonic() - t
            rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # kB on Linux
            print(f"{case.name}: {seconds:.1f} s, peak RSS {rss_kb / 1024 ** 2:.2f} GB", flush=True)
    return {"output": output, "part": dst if opts.part else None,
            "seconds": round(seconds, 1), "peak_rss_gb": round(rss_kb / 1024 ** 2, 2)}


def differ(out, ref):
    """'identical' / 'N pixels differ (P%)' / a size mismatch, output against reference."""
    a, b = Image.open(out), Image.open(ref)
    if a.size != b.size:
        return f"size {a.size[0]}x{a.size[1]}, reference {b.size[0]}x{b.size[1]}"
    n = int((np.asarray(a.convert("RGB")) != np.asarray(b.convert("RGB"))).any(-1).sum())
    if n:
        return f"{n} pixels differ ({100 * n / (a.size[0] * a.size[1]):.3f}%)"
    with open(out, "rb") as f, open(ref, "rb") as g:
        return "identical" if f.read() == g.read() else "identical pixels, the files differ"


def check(case, res):
    """The status of a finished case: its output (and part) against the references."""
    status = differ(res["output"], case.ref)
    if case.part_ref:
        part = differ(res["part"], case.part_ref)
        with open(part_json_path(res["part"])) as f, open(part_json_path(case.part_ref)) as g:
            same_json = json.load(f) == json.load(g)
        if part != "identical" or not same_json:
            status += f"; part: {part}" + ("" if same_json else ", the JSON differs")
    return status


def copy_new(src, dst):
    if os.path.exists(dst):
        raise SystemExit(f"ERROR: {dst} exists; --make never overwrites")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    print(f"made {dst}", flush=True)


def make_refs(case, res):
    """--make: copy the output of a case without references to its references."""
    if case.part_ref:  # its palette is in the JSON (the part's palette text is <name>_palette.txt)
        copy_new(res["part"], case.part_ref)
        copy_new(part_json_path(res["part"]), part_json_path(case.part_ref))
        return
    copy_new(res["output"], case.ref)
    copy_new(palette_txt_path(res["output"]), palette_txt_path(case.ref))


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m realtest.golden",
                                description="Convert every reference case and compare bit for bit.")
    p.add_argument("cases", nargs="*", help="case names or patterns (default: all)")
    p.add_argument("--jobs", default="auto",
                   help="cases at the same time, each in its own process: a number, or auto "
                        "(default: as many as the available memory holds)")
    p.add_argument("--make", action="store_true",
                   help="convert only the cases without a reference and store their output as it")
    p.add_argument("--list", action="store_true", help="list the cases and their references")
    a = p.parse_args(argv)
    todo = [c for c in cases() if not a.cases or any(fnmatch.fnmatch(c.name, q) for q in a.cases)]
    if a.list:
        for c in todo:
            print(f"{c.name:<28} {c.src}\n{'':<28} -> {', '.join(c.refs)}")
        return
    if not todo:
        raise SystemExit(f"ERROR: no case matches {' '.join(a.cases)}")
    if a.make:
        todo = [c for c in todo if not os.path.exists(c.part_ref or c.ref)]
        if not todo:
            print("every reference exists; nothing to make")
            return
    else:
        missing = [r for c in todo for r in c.refs if not os.path.exists(r)]
        if missing:
            raise SystemExit("ERROR: missing references (python -m realtest.golden --make):\n  "
                             + "\n  ".join(missing))
    missing = sorted({c.src for c in todo if not os.path.exists(c.src)})
    if missing:
        raise SystemExit("ERROR: missing sources (realtest renders: python -m realtest.render):\n  "
                         + "\n  ".join(missing))
    if a.jobs == "auto":
        a.jobs, why = auto_jobs(len(todo))
        print(f"--jobs auto: {a.jobs} ({why})", flush=True)
    elif a.jobs.isdigit() and int(a.jobs) >= 1:
        a.jobs = int(a.jobs)
    else:
        raise SystemExit("ERROR: --jobs must be auto or at least 1")
    for v in THREAD_VARS:  # read by numpy in the spawned children
        os.environ.setdefault(v, "1")
    root = os.path.join(OUT_ROOT, "golden", f"{time.strftime('%Y%m%d-%H%M')}_{git_stamp()}")
    os.makedirs(root, exist_ok=False)
    print(f"golden folder: {root} ({len(todo)} cases)", flush=True)
    t = time.monotonic()
    with ProcessPoolExecutor(max_workers=a.jobs, mp_context=multiprocessing.get_context("spawn"),
                             max_tasks_per_child=1) as ex:
        futures = [ex.submit(run_case, c, os.path.join(root, c.name), a.jobs == 1) for c in todo]
        where = dict(zip(futures, todo))
        for f in as_completed(futures):
            state = (f"{f.result()['seconds']:.0f} s, peak RSS {f.result()['peak_rss_gb']:.2f} GB"
                     if f.exception() is None else f"FAILED: {f.exception()}")
            print(f"{where[f].name}: {state}", flush=True)
    if a.make:  # plain cases first: a part case is checked against the `both` reference
        for c, f in sorted(zip(todo, futures), key=lambda cf: cf[0].part_ref is not None):
            if f.exception() is None:
                make_refs(c, f.result())
    lines, bad = [], 0
    for c, f in zip(todo, futures):
        if f.exception() is not None:
            status, s, rss = f"FAILED: {f.exception()}", "-", "-"
        else:
            res = f.result()
            status = check(c, res) if os.path.exists(c.ref) else "no reference"
            s, rss = f"{res['seconds']:.0f}", f"{res['peak_rss_gb']:.2f}"
        bad += status != "identical"
        lines.append(f"{c.name:<28} {s:>5} {rss:>6}  {status}")
    head = f"{'case':<28} {'s':>5} {'GB':>6}  status"
    with open(os.path.join(root, "summary.txt"), "w") as out:
        out.write(head + "\n" + "\n".join(lines) + "\n")
    print("\n" + head + "\n" + "\n".join(lines))
    print(f"\nsummary: {os.path.join(root, 'summary.txt')} ({len(todo)} cases, --jobs {a.jobs}, "
          f"{time.monotonic() - t:.0f} s)")
    if bad:
        raise SystemExit(f"ERROR: {bad} of {len(todo)} cases not identical")


if __name__ == "__main__":
    main()
