"""Run the pipeline on the rendered real designs and compare the outputs.

python -m realtest.run [--jobs N|auto] [DESIGN.bmp ...]
    (default: data/real_designs/*/*.bmp)

Every design is rendered first (`realtest.render`, deterministic), then
converted in both variants (aligned, shifted) and both modes (--symmetry
auto, none) with the carpet size computed back from the grid, reed /
density from the header, the design's used yarns as the palette, --stretch,
BMP and --debug-dir. `pipeline.convert()` is called directly, so the
rendered image is not moved. Every run goes to
data/realtest/<YYYYMMDD-HHMM>_<git short hash>/<name>/<variant>_<mode>/
(console output and the run's peak RSS in run.log, the output BMP,
regions.png, the compare report and images); summary.txt holds one line
per run, in a fixed order, once all runs are done.

The renders and every run are each done in a fresh process (a child's
ru_maxrss starts from its parent's peak, so the parent never renders or
converts), --jobs N of them at a time; with N > 1 a run's console output
goes to its run.log only. --jobs auto (the default) runs as many as the
available memory holds (MemAvailable minus RESERVE_GB, RUN_PEAK_GB per run),
at most one per CPU and one per run. The pipeline is single-threaded numpy,
so the children get OMP_NUM_THREADS=1 and OPENBLAS_NUM_THREADS=1 unless
they are set.
"""

import argparse
import contextlib
import hashlib
import json
import multiprocessing
import os
import resource
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
from PIL import Image

from img2texcelle import Options, convert
from img2texcelle.grid import default_min_area, knot_size_mm

from . import compare, render

OUT_ROOT = "data/realtest"
MODES = ("auto", "none")
THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")
RUN_PEAK_GB = 2.2   # a run's peak RSS (2026-09-26: 003 2.0 GB, 2 1.9 GB)
RESERVE_GB = 1.0    # memory left free by --jobs auto


class Tee:
    """Write to several streams (the console and run.log)."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for s in self.streams:
            s.write(text)
        return len(text)

    def flush(self):
        for s in self.streams:
            s.flush()


def git_stamp():
    """The short commit hash, with -dirty when img2texcelle/ has uncommitted changes."""
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()
    try:
        stamp = git("rev-parse", "--short", "HEAD")
        if git("status", "--porcelain", "img2texcelle"):
            stamp += "-dirty"
        return stamp
    except (OSError, subprocess.CalledProcessError):
        return "nogit"


def auto_jobs(runs):
    """(jobs, reason): as many runs at a time as the available memory holds,
    at most one per CPU and one per run."""
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    try:
        with open("/proc/meminfo") as f:
            avail_gb = next(int(line.split()[1]) for line in f if line.startswith("MemAvailable:")) / 1024 ** 2
    except (OSError, StopIteration):
        return 1, "no MemAvailable in /proc/meminfo"
    by_memory = max(1, int((avail_gb - RESERVE_GB) / RUN_PEAK_GB))
    return (min(runs, cpus, by_memory),
            f"{avail_gb:.1f} GB available - {RESERVE_GB:g} GB reserve = {by_memory} runs of "
            f"{RUN_PEAK_GB:g} GB, {cpus} CPUs, {runs} runs")


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def run_options(design, mode, debug_dir=None):
    """The Options of a run of `design` in `mode` (auto / none): the carpet
    size computed back from the grid, reed / density from the header, the
    used yarns as the palette, the default min area, --stretch, BMP."""
    width_cm, height_cm = design.carpet_cm
    min_area = default_min_area(*knot_size_mm(width_cm, height_cm, *design.grid))
    return Options(width_cm, height_cm, reed=design.reed, density=design.density,
                   palette=design.colors, min_area=min_area, symmetry=mode, stretch=True,
                   fmt="bmp", debug_dir=debug_dir)


def run_one(design_path, variant, mode, src, ideal_path, run_dir, echo=True):
    """One conversion plus its comparison, meant for a fresh process; returns
    the compare numbers with the run's seconds and peak RSS. `echo`: the
    console output also goes to the console, not only to run.log."""
    design = render.read_design(design_path)
    os.makedirs(run_dir, exist_ok=True)
    nx, ny = design.grid
    opts = run_options(design, mode, debug_dir=run_dir)
    width_cm, height_cm, min_area = opts.width_cm, opts.height_cm, opts.min_area
    dst = os.path.join(run_dir, f"{design.name}_{variant}_{mode}.bmp")
    log_path = os.path.join(run_dir, "run.log")
    with open(log_path, "w") as log:
        tee = Tee(sys.__stdout__, log) if echo else log
        with contextlib.redirect_stdout(tee), contextlib.redirect_stderr(tee):
            print(f"== {design.name} {variant} {mode}: {src} (sha256 {sha256(src)[:16]})\n"
                  f"   Options(width_cm={width_cm!r}, height_cm={height_cm!r}, reed={design.reed}, "
                  f"density={design.density}, {len(design.used)} yarns, min_area={min_area}, "
                  f"symmetry={mode!r}, stretch=True, fmt='bmp')", flush=True)
            t = time.monotonic()
            convert(src, dst, opts)
            seconds = time.monotonic() - t
            print(f"convert: {seconds:.0f} s", flush=True)
    out_size = Image.open(dst).size
    if out_size != (nx, ny):
        raise SystemExit(f"ERROR: {dst} is {out_size[0]} x {out_size[1]} knots, the design "
                         f"{nx} x {ny}")
    regions = os.path.join(run_dir, "regions.png") if mode == "none" else None
    res = compare.compare_files(design_path, dst, opts.min_area, mode, variant, run_dir,
                                ideal_path if mode == "none" else None, regions,
                                {"seconds": round(seconds, 1), "source": src,
                                 "source_sha256": sha256(src)})
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # kB on Linux
    with open(log_path, "a") as log:
        log.write(f"peak RSS: {rss_kb / 1024 ** 2:.2f} GB ({rss_kb} kB)\n")
    res["peak_rss_gb"] = round(rss_kb / 1024 ** 2, 2)
    return res


SUMMARY_HEAD = (f"{'design':<22} {'variant':<8} {'mode':<5} {'E':>8} {'E_p':>8} "
                f"{'input':>6} {'thin':>6} {'foreign':>7} {'edge':>6} {'unexp':>6} "
                f"{'lost 1 / 2-4 / 5-19 / 20+':<34} {'cleanup -/+':>12} {'top pair (knots, dE)':<34} "
                f"{'s':>5}")


def summary_line(name, res):
    pct = lambda v: f"{100 * v:.3f}%"
    lost = " ".join(f"{a}/{b}" for a, b in res["lost_components"].values())
    cleanup = f"{res['cleanup']['broke']}/{res['cleanup']['fixed']}" if "cleanup" in res else "-"
    top = res["confused"][0] if res["confused"] else None
    pair = (f"{top['right']}->{top['output']} ({top['knots']}, {top['delta_e']})" if top else "-")
    t = res["types"]
    return (f"{name:<22} {res['variant']:<8} {res['mode']:<5} {pct(res['E']):>8} "
            f"{pct(res['E_p']) if 'E_p' in res else '-':>8} {t['input'] if 'E_p' in res else '-':>6} {t['thin']:>6} "
            f"{t['foreign']:>7} {t['edge']:>6} {res.get('unexpected', '-'):>6} {lost:<34} "
            f"{cleanup:>12} {pair:<34} {res['seconds']:>5.0f}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m realtest.run",
                                description="Render the real designs, convert them and compare.")
    p.add_argument("designs", nargs="*", help=f"design BMP/TIFF files (default {render.DESIGNS_GLOB})")
    p.add_argument("--jobs", default="auto",
                   help="runs at the same time, each in its own process: a number, or auto "
                        "(default: as many as the available memory holds)")
    a = p.parse_args(argv)
    if a.jobs != "auto" and not (a.jobs.isdigit() and int(a.jobs) >= 1):
        raise SystemExit("ERROR: --jobs must be auto or at least 1")
    paths = render.design_paths(a.designs)
    if not paths:
        raise SystemExit(f"ERROR: no designs ({render.DESIGNS_GLOB})")
    if a.jobs == "auto":
        a.jobs, why = auto_jobs(len(paths) * len(render.VARIANTS) * len(MODES))
        print(f"--jobs auto: {a.jobs} ({why})", flush=True)
    else:
        a.jobs = int(a.jobs)
    for v in THREAD_VARS:  # read by numpy in the spawned children
        os.environ.setdefault(v, "1")
    unset = [v for v in THREAD_VARS if os.environ[v] != "1"]
    if a.jobs > 1 and unset:
        print(f"warning: {', '.join(unset)} not 1: numpy's threads of {a.jobs} parallel "
              f"runs share the cores and slow each other down", flush=True)
    root = os.path.join(OUT_ROOT, f"{time.strftime('%Y%m%d-%H%M')}_{git_stamp()}")
    os.makedirs(root, exist_ok=False)
    print(f"run folder: {root}", flush=True)
    names = [render.read_design(path).name for path in paths]
    t = time.monotonic()
    with ProcessPoolExecutor(max_workers=a.jobs, mp_context=multiprocessing.get_context("spawn"),
                             max_tasks_per_child=1) as ex:
        # all renders first, then the runs
        renders = [f.result() for f in [ex.submit(write_renders, path) for path in paths]]
        tasks = [(name, path, variant, mode, *made[variant],
                  os.path.join(root, name, f"{variant}_{mode}"))
                 for name, path, made in zip(names, paths, renders)
                 for variant in render.VARIANTS for mode in MODES]
        futures = [ex.submit(run_one, *task[1:], a.jobs == 1) for task in tasks]
        if a.jobs > 1:
            where = {f: task for f, task in zip(futures, tasks)}
            for f in as_completed(futures):
                name, _, variant, mode = where[f][:4]
                state = (f"{f.result()['seconds']:.0f} s, peak RSS {f.result()['peak_rss_gb']:.2f} GB"
                         if f.exception() is None else f"FAILED: {f.exception()}")
                print(f"{name} {variant} {mode}: {state}", flush=True)
    lines, failed = [], []
    for task, f in zip(tasks, futures):
        if f.exception() is None:
            lines.append(summary_line(task[0], f.result()))
        else:
            failed.append(f"{task[0]} {task[2]} {task[3]}: {f.exception()}")
    with open(os.path.join(root, "summary.txt"), "w") as out:
        out.write(SUMMARY_HEAD + "\n" + "\n".join(lines) + "\n")
    print("\n" + SUMMARY_HEAD + "\n" + "\n".join(lines))
    print(f"\nsummary: {os.path.join(root, 'summary.txt')} ({len(tasks)} runs, --jobs {a.jobs}, "
          f"{time.monotonic() - t:.0f} s)")
    if failed:
        raise SystemExit("ERROR: failed runs:\n  " + "\n  ".join(failed))


def write_renders(path):
    """`render.write_renders` for one design file, in its own process."""
    return render.write_renders(render.read_design(path))


if __name__ == "__main__":
    main()
