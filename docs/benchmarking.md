# Benchmarking protocol

How performance is measured, and what the numbers can and cannot say.

## 1. Driver contract

`bench/run_bench.sh` calls the driver once per configuration and expects:

```sh
advdiff2d kernel=incremental nx=N ny=N steps=S reps=R warmup=W output=csv
```

| Option | Meaning |
|---|---|
| `kernel` | kernel to run: `incremental` (default), `weighted` or `naive`; unknown values are an error |
| `steps` | time steps in one repetition |
| `reps` | number of timed repetitions |
| `warmup` | number of untimed repetitions run before the timed ones |
| `output` | `text` (default, human-readable) or `csv` |

With `output=csv`, standard output holds exactly one header line and one line
per timed repetition, and nothing else (diagnostics go to standard error):

```
kernel,nx,ny,steps,rep,time_s,mlups,mass_rel_err
weighted,512,512,763,0,0.4421,449.8,4.4e-16
...
```

- `time_s`: wall-clock time of the `steps` time steps of one repetition,
  measured with `std::chrono::steady_clock`. It includes the periodic boundary
  update, which is part of a step; it excludes allocation and initialization.
- `mlups`: `nx * ny * steps / time_s / 1e6`, million lattice (cell) updates
  per second.
- `mass_rel_err`: relative change of the total mass during the repetition,
  `|M_end - M_start| / M_start`, where `M_start` is the mass at the start of
  that repetition. A sanity check that the run computed something meaningful.
- The field is allocated and initialized once; repetitions continue the same
  simulation. Warm-up repetitions absorb first-touch page faults and cache
  effects of the first steps.

### MPI driver

`advdiff2d_mpi` accepts the same options as `advdiff2d`, except `kernel`
(each rank runs the `incremental` kernel on its band), and follows the same
CSV contract:

```sh
mpirun -n P advdiff2d_mpi nx=N ny=M steps=S reps=R warmup=W output=csv
```

- Only rank 0 writes to standard output: one header, identical to the one of
  `advdiff2d`, then one line per timed repetition. The `kernel` column holds
  `mpi`.
- `time_s` is the **maximum over the ranks** of the time of the repetition
  (`MPI_Wtime`, ranks synchronized by a barrier before each repetition): a
  step is finished only when the slowest rank has finished it.
- `mass_rel_err` uses the global mass (sum over the ranks).

`run_bench.sh` prepends `label,commit,threads,ranks,mode` to each line, where
`mode` is `strong` or `weak` (see §2), and checks the header and the number of
lines. Files written before MPI support have no `ranks` and `mode` columns;
`bench/plot.py` reads them as 1 rank, `strong`.

## 2. Protocol

- **Release build, no sanitizers.** The script refuses other builds unless
  `-f` is given.
- **Repetitions.** Each configuration runs 1 warm-up and 7 timed repetitions by
  default. Results report the **median**, with min and max to show the spread.
- **Duration.** The number of steps is chosen so that each repetition performs
  about 2·10⁸ cell updates (tenths of a second to a few seconds), well above
  the clock resolution and the timer overhead.
- **Grid sizes** cover the memory hierarchy: 128² (two fields ≈ 0.3 MB,
  in L2), 512² (≈ 4 MB, in L3 on current runners), 2048² (≈ 67 MB),
  4096² (≈ 270 MB) and 8192² (≈ 1.07 GB), far above the last-level cache, in
  main memory.
- **Test case.** Driver defaults: Gaussian of width 0.05 L centred in the
  domain, u = 1, v = 0.5, kappa = 1e-4, S = 0.9. The kernel has no
  data-dependent branch, so its speed hardly depends on these values;
  they are fixed so that every run measures the same computation.
- **MPI runs** (`-m`, `-e`) use `advdiff2d_mpi`, launched with
  `mpirun -n P --oversubscribe --map-by core --bind-to core:overload-allowed`,
  1 OpenMP thread per rank; extra flags can be passed in `MPIRUN_FLAGS`.
  They are skipped with a warning if `advdiff2d_mpi` or `mpirun` is missing.
  - **Strong scaling** (`-m`, rank counts): the grids of `-s`, split among
    more and more ranks.
  - **Weak scaling** (`-e`, base sizes n): grid n × (n·P), so that each rank
    keeps an n × n band, and the same number of steps for every P (set by
    n²). Ideally the time does not change with P.
- **Traceability.** Each run writes `results/<UTC time>_<label>/` with `raw.csv`
  (every repetition) and `env.txt` (commit, compiler, flags, CPU model, `lscpu`,
  memory, `OMP_*` variables, MPI version and `mpirun` command). Runs kept in `results/` are taken from `main`.
  Commits of runs taken on branches are preserved with a `bench/<date>` tag.

## 3. Derived quantities

- **Effective bandwidth** = MLUP/s × bytes per update. The default of 24 bytes
  assumes the minimum traffic per cell: read `c`, write `c_new`, and the
  write-allocate read of `c_new`; neighbors are assumed to come from cache.
  It is a model, not a measurement, and is labelled as such.
- **Main-memory ceiling.** Before the kernels, `run_bench.sh` runs
  `bench/stream.cpp`, a mini-STREAM, once per thread count, in the same job.
  Its `scale` kernel (`a[i] = s * b[i]`, on arrays far larger than the
  last-level cache) has the same minimal traffic as one stencil update: read
  one value, write one. Its best element rate (million elements per second)
  is therefore the highest update rate, in MLUP/s, that a memory-bound stencil
  can reach on grids that do not fit in cache. Results are given as a
  percentage of it. Grids that fit in cache can exceed it: the ceiling only
  bounds the main-memory regime. A plain copy is not used, because compilers
  turn it into `memcpy`, which may bypass the cache with non-temporal stores
  and avoid the write-allocate traffic that the stencil pays.
- **Sequential and parallel kernels.** Sequential kernels (`-k`) do not
  depend on the thread count and run once, on 1 thread. Parallel kernels
  (`-p`) run once per value of `-t`. Threads are placed with
  `OMP_PROC_BIND=close` and `OMP_PLACES=cores` in the benchmark workflow.
- **Workers.** A run uses threads × ranks cores. The main-memory ceiling of
  a run with p workers is the one STREAM measured with p threads:
  `run_bench.sh` runs STREAM for every thread count and every rank count.
- **Speedup** S(p) = T_ref / T(p), and **efficiency** E(p) = S(p) / p, from
  median times, against threads (`plot.py threads`, runs on 1 rank) or ranks
  (`plot.py ranks`, runs on 1 thread). Two references are reported:
  - the same parallel code on 1 thread or 1 rank: it measures how the parallel
    code scales (`summary_threads.md`, `summary_ranks.md`);
  - the best sequential kernel on 1 thread (`--baseline`, `incremental` by
    default in the workflow): it measures what parallelism actually brings
    over the best sequential code (`summary_threads_vs_<baseline>.md`,
    `summary_ranks_vs_<baseline>.md`). This is the honest figure; the first
    one hides the overhead of the parallel code.
- **Weak-scaling efficiency** E(P) = T(1) / T(P) (`plot.py weak`,
  `summary_weak.md`): each rank does the same work, so any increase of the
  time is overhead (communication, synchronization, shared memory bandwidth).

## 4. Limits of these measurements

- **Shared virtual machines.** GitHub-hosted runners are VMs on shared hosts:
  the CPU model changes between jobs and neighbors add noise. Only results
  from **the same job** are compared; `env.txt` records the machine.
- **Few cores.** Public-repository runners have 4 vCPUs, which may be 2
  physical cores with 2 hardware threads each (see `Thread(s) per core` in
  `env.txt`). Scaling beyond the number of physical cores is not expected to
  be linear, and nothing is extrapolated beyond 4.
- **One node.** MPI runs on one machine communicate through shared memory: no
  network latency or bandwidth is measured. Ranks also share the memory
  bandwidth of the node, like threads: on large grids, MPI cannot do better
  than the same ceiling as OpenMP.
- **Oversubscription.** With more ranks than physical cores, ranks share a
  core (`--oversubscribe`, `overload-allowed`); Open MPI ranks wait for
  messages by busy-polling, which may cost more on a shared core than
  OpenMP threads do.
- **Frequency.** Turbo and frequency scaling are not controlled on these VMs.
