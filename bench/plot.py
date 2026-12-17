#!/usr/bin/env python3
"""Summarizes and plots benchmark results produced by bench/run_bench.sh.

Usage:
  bench/plot.py size    RAW.csv [RAW.csv ...] [--bytes-per-update B]
  bench/plot.py threads RAW.csv [RAW.csv ...] [--baseline KERNEL]
  bench/plot.py ranks   RAW.csv [RAW.csv ...] [--baseline KERNEL]
  bench/plot.py weak    RAW.csv [RAW.csv ...]

`size`    : median throughput (MLUP/s) against the grid size, one curve per
            kernel, thread count and rank count (strong-scaling runs only).
`threads` : speedup and parallel efficiency against the thread count (runs on
            1 rank), one curve per parallel kernel and grid size, relative to
            the same kernel on 1 thread, or to --baseline on 1 thread.
`ranks`   : the same against the number of MPI ranks (runs on 1 thread),
            relative to the same driver on 1 rank, or to --baseline.
`weak`    : weak scaling (MPI): time and efficiency T(1) / T(p) against the
            number of ranks, each rank keeping the same band of nx x nx cells.

Files written by run_bench.sh before MPI support have no `ranks` and `mode`
columns: they are read as 1 rank, strong scaling.

Each repetition is one sample. Points are medians, bars span min to max.
If a stream.csv file (written by run_bench.sh) sits next to the first CSV
file, the main-memory ceiling it measured is drawn and each result is given
as a percentage of it. The figure (PNG) and a Markdown table are written next
to the first CSV file. See docs/benchmarking.md.
"""

import argparse
import csv
import pathlib
import statistics
import sys
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402


def load(paths):
    rows = []
    for path in paths:
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                r.setdefault("ranks", "1")  # files written before MPI support
                r.setdefault("mode", "strong")
                rows.append(r)
    if not rows:
        sys.exit("error: no data")
    labels = {(r["label"], r["commit"]) for r in rows}
    if len(labels) > 1:
        print(f"warning: mixing several machines or commits: {sorted(labels)}",
              file=sys.stderr)
    return rows


def load_ceilings(out_dir):
    """Returns {workers: ceiling in MLUP/s} from stream.csv (scale kernel), if any.

    STREAM runs with OpenMP threads; the ceiling for p workers (threads x
    ranks) is the one measured with p threads."""
    path = out_dir / "stream.csv"
    if not path.exists():
        return {}
    with open(path, newline="") as f:
        return {int(r["threads"]): float(r["melem_s"])
                for r in csv.DictReader(f) if r["kernel"] == "scale"}


def aggregate(rows):
    """Groups repetitions by configuration; returns {key: stats}."""
    groups = defaultdict(list)
    for r in rows:
        key = (r["kernel"], int(r["threads"]), int(r["ranks"]), r["mode"],
               int(r["nx"]), int(r["ny"]))
        groups[key].append((float(r["time_s"]), float(r["mlups"]), int(r["steps"])))
    stats = {}
    for key, samples in groups.items():
        times = [t for t, _, _ in samples]
        mlups = [m for _, m, _ in samples]
        stats[key] = {
            "n": len(samples),
            "steps": samples[0][2],
            "time_median": statistics.median(times),
            "mlups_median": statistics.median(mlups),
            "mlups_min": min(mlups),
            "mlups_max": max(mlups),
            # Spread of the repetitions, relative to the median.
            "spread": (max(mlups) - min(mlups)) / statistics.median(mlups),
        }
    return stats


def title_of(rows):
    first = rows[0]
    return f"{first['label']} @ {first['commit']}"


def workers_label(threads, ranks):
    text = f"{threads} thread(s)"
    return text if ranks == 1 else f"{text} x {ranks} rank(s)"


def plot_size(rows, stats, out_dir, bytes_per_update, ceilings):
    # Weak-scaling runs are left out: their grid grows with the ranks.
    strong = {k: v for k, v in stats.items() if k[3] == "strong"}
    curves = defaultdict(list)
    for (kernel, threads, ranks, _, nx, ny), s in sorted(strong.items()):
        curves[(kernel, threads, ranks)].append((nx * ny, s))

    fig, ax = plt.subplots(figsize=(10, 4.5))
    for (kernel, threads, ranks), points in sorted(curves.items()):
        cells = [c for c, _ in points]
        med = [s["mlups_median"] for _, s in points]
        low = [s["mlups_median"] - s["mlups_min"] for _, s in points]
        high = [s["mlups_max"] - s["mlups_median"] for _, s in points]
        ax.errorbar(cells, med, yerr=[low, high], marker="o", capsize=3,
                    label=f"{kernel}, {workers_label(threads, ranks)}")
    workers_shown = [w for w in sorted({t * r for _, t, r in curves}) if w in ceilings]
    for workers, style in zip(workers_shown, ["--", ":", "-.", (0, (5, 1))]):
        ax.axhline(ceilings[workers], linestyle=style, color="gray",
                   label=f"main-memory ceiling, {workers} worker(s) "
                         f"(STREAM scale, {ceilings[workers]:.0f} MLUP/s)")
    ax.set_xscale("log")
    ax.set_xlabel("grid cells (nx × ny)")
    ax.set_ylabel("throughput (MLUP/s)")
    ax.set_ylim(bottom=0)
    ax.grid(True, which="both", alpha=0.3)
    # Outside the axes: with several kernels, a legend inside hides the data.
    ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), fontsize=8)
    ax.set_title(f"Throughput vs grid size — {title_of(rows)}\n"
                 "median of repetitions, bars: min–max", fontsize=10)
    fig.tight_layout()
    png = out_dir / "throughput_vs_size.png"
    fig.savefig(png, dpi=150)

    lines = [
        f"Results for {title_of(rows)}. Effective bandwidth assumes "
        f"{bytes_per_update:g} bytes per cell update.",
    ]
    if ceilings:
        lines.append(
            "Ceiling: element rate of the STREAM scale kernel in the same job "
            "(main memory). It bounds grids larger than the last-level cache; "
            "cache-resident grids can exceed it. Workers = threads x ranks; "
            "the ceiling for p workers is measured with p threads.")
    lines += [
        "",
        "| kernel | threads | ranks | grid | steps | reps | median MLUP/s | min–max "
        "| spread | eff. GB/s | % of ceiling |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (kernel, threads, ranks, _, nx, ny), s in sorted(strong.items()):
        gbs = s["mlups_median"] * bytes_per_update / 1e3
        workers = threads * ranks
        ratio = (f"{100 * s['mlups_median'] / ceilings[workers]:.0f} %"
                 if workers in ceilings else "–")
        lines.append(
            f"| {kernel} | {threads} | {ranks} | {nx}×{ny} | {s['steps']} | {s['n']} "
            f"| {s['mlups_median']:.1f} | {s['mlups_min']:.1f}–{s['mlups_max']:.1f} "
            f"| {100 * s['spread']:.1f} % | {gbs:.2f} | {ratio} |")
    return png, lines


def plot_strong(rows, stats, out_dir, axis, baseline=None):
    """Strong scaling against `axis`: "threads" (runs on 1 rank) or "ranks"
    (runs on 1 thread)."""
    other = "ranks" if axis == "threads" else "threads"
    by_size = defaultdict(dict)
    for (kernel, threads, ranks, mode, nx, ny), s in stats.items():
        count = {"threads": threads, "ranks": ranks}
        if mode == "strong" and count[other] == 1:
            by_size[(kernel, nx, ny)][count[axis]] = s

    unit = "thread" if axis == "threads" else "rank"
    reference = (f"the median time of `{baseline}` on 1 thread and 1 rank" if baseline
                 else f"the median time of the same kernel on 1 {unit}")
    fig, (ax_s, ax_e) = plt.subplots(1, 2, figsize=(10, 4.2))
    max_count = 1
    lines = [
        f"Results for {title_of(rows)}. Speedup S(p) = T_ref / T(p), where T_ref "
        f"is {reference}; efficiency E(p) = S(p) / p. Median times.",
        "",
        f"| kernel | grid | {axis} | median time (s) | speedup | efficiency |",
        "|---|---|---|---|---|---|",
    ]
    for (kernel, nx, ny), per_count in sorted(by_size.items()):
        if len(per_count) < 2 or kernel == baseline:
            continue  # sequential kernel: run on one count only
        if baseline:
            ref = stats.get((baseline, 1, 1, "strong", nx, ny))
        else:
            ref = per_count.get(1)
        if ref is None:
            print(f"warning: no reference run ({baseline or kernel}, 1 {unit}) "
                  f"for {nx}x{ny}, {kernel} skipped", file=sys.stderr)
            continue
        t_ref = ref["time_median"]
        ps = sorted(per_count)
        speedup = [t_ref / per_count[p]["time_median"] for p in ps]
        efficiency = [s / p for s, p in zip(speedup, ps)]
        max_count = max(max_count, ps[-1])
        label = f"{kernel}, {nx}×{ny}"
        ax_s.plot(ps, speedup, marker="o", label=label)
        ax_e.plot(ps, efficiency, marker="o", label=label)
        for p, s, e in zip(ps, speedup, efficiency):
            lines.append(f"| {kernel} | {nx}×{ny} | {p} "
                         f"| {per_count[p]['time_median']:.4f} | {s:.2f} | {e:.2f} |")

    if len(lines) == 4:
        return None, None  # no scaling data for this axis
    ideal = list(range(1, max_count + 1))
    ax_s.plot(ideal, ideal, linestyle="--", color="gray", label="ideal")
    ax_e.axhline(1.0, linestyle="--", color="gray", label="ideal")
    for ax, ylabel in ((ax_s, "speedup"), (ax_e, "parallel efficiency")):
        ax.set_xlabel(axis)
        ax.set_ylabel(ylabel)
        ax.set_xticks(ideal)
        ax.set_ylim(bottom=0)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    versus = f", speedup vs {baseline} on 1 thread" if baseline else ""
    fig.suptitle(f"Strong scaling ({axis}) — {title_of(rows)} (median times{versus})",
                 fontsize=10)
    fig.tight_layout()
    suffix = f"_vs_{baseline}" if baseline else ""
    png = out_dir / f"scaling_{axis}{suffix}.png"
    fig.savefig(png, dpi=150)
    return png, lines


def plot_weak(rows, stats, out_dir):
    """Weak scaling: each rank keeps an nx x nx band, the grid is nx x (nx * p)."""
    by_base = defaultdict(dict)
    for (kernel, threads, ranks, mode, nx, ny), s in stats.items():
        if mode == "weak":
            by_base[(kernel, threads, nx)][ranks] = s

    fig, (ax_t, ax_e) = plt.subplots(1, 2, figsize=(10, 4.2))
    max_ranks = 1
    lines = [
        f"Results for {title_of(rows)}. Weak scaling: each rank keeps nx × nx "
        "cells and the same number of steps, so ideally the time does not change. "
        "Efficiency E(p) = T(1) / T(p). Median times.",
        "",
        "| kernel | cells per rank | ranks | grid | median time (s) | efficiency |",
        "|---|---|---|---|---|---|",
    ]
    for (kernel, threads, n), per_ranks in sorted(by_base.items()):
        if 1 not in per_ranks:
            print(f"warning: no 1-rank weak run for {kernel}, n={n}, skipped",
                  file=sys.stderr)
            continue
        t1 = per_ranks[1]["time_median"]
        ps = sorted(per_ranks)
        times = [per_ranks[p]["time_median"] for p in ps]
        efficiency = [t1 / t for t in times]
        max_ranks = max(max_ranks, ps[-1])
        label = f"{kernel}, {n}×{n} per rank"
        if threads != 1:
            label += f", {threads} thread(s)"
        ax_t.plot(ps, times, marker="o", label=label)
        ax_e.plot(ps, efficiency, marker="o", label=label)
        for p, t, e in zip(ps, times, efficiency):
            lines.append(f"| {kernel} | {n}×{n} | {p} | {n}×{n * p} | {t:.4f} | {e:.2f} |")

    if len(lines) == 4:
        return None, None  # no weak-scaling runs
    ticks = list(range(1, max_ranks + 1))
    ax_e.axhline(1.0, linestyle="--", color="gray", label="ideal")
    for ax, ylabel in ((ax_t, "median time per repetition (s)"),
                       (ax_e, "weak-scaling efficiency")):
        ax.set_xlabel("ranks")
        ax.set_ylabel(ylabel)
        ax.set_xticks(ticks)
        ax.set_ylim(bottom=0)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle(f"Weak scaling — {title_of(rows)} (median times)", fontsize=10)
    fig.tight_layout()
    png = out_dir / "scaling_weak.png"
    fig.savefig(png, dpi=150)
    return png, lines


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["size", "threads", "ranks", "weak"])
    parser.add_argument("csv", nargs="+", type=pathlib.Path)
    parser.add_argument("--baseline", default=None,
                        help="threads and ranks modes: compute speedups against "
                             "this kernel on 1 thread and 1 rank (e.g. the best "
                             "sequential kernel) instead of the same kernel on 1 "
                             "thread or 1 rank")
    parser.add_argument("--bytes-per-update", type=float, default=24.0,
                        help="memory traffic per cell update, for the effective "
                             "bandwidth (default: 24 = read c, write c_new, "
                             "write-allocate)")
    args = parser.parse_args()

    rows = load(args.csv)
    stats = aggregate(rows)
    out_dir = args.csv[0].parent

    if args.mode == "size":
        png, lines = plot_size(rows, stats, out_dir, args.bytes_per_update,
                               load_ceilings(out_dir))
        md = out_dir / "summary_size.md"
    elif args.mode == "weak":
        png, lines = plot_weak(rows, stats, out_dir)
        md = out_dir / "summary_weak.md"
    else:
        png, lines = plot_strong(rows, stats, out_dir, args.mode, args.baseline)
        md = out_dir / (f"summary_{args.mode}_vs_{args.baseline}.md" if args.baseline
                        else f"summary_{args.mode}.md")

    if png is None:
        print(f"warning: no data for mode '{args.mode}', nothing written",
              file=sys.stderr)
        return
    md.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nwrote {png} and {md}", file=sys.stderr)


if __name__ == "__main__":
    main()
