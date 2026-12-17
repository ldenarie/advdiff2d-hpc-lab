#!/usr/bin/env bash
# Runs the benchmark matrix and stores raw results with a description of the
# machine and the build, after measuring the memory bandwidth of the machine
# with bench/stream.cpp. See docs/benchmarking.md for the protocol and the
# contract the drivers must follow.
#
# Usage: bench/run_bench.sh [options]
#   -b DIR    build directory containing the drivers  (default: build-release)
#   -o DIR    root directory for results               (default: results)
#   -l LABEL  machine label used in the output name    (default: short hostname)
#   -s LIST   grid sizes n (n x n grid)                (default: "128 512 2048 4096 8192")
#   -k LIST   sequential kernels, run once with 1 thread (default: "naive weighted incremental")
#   -p LIST   parallel kernels, run for each value of -t (default: "omp")
#   -t LIST   values of OMP_NUM_THREADS for -p kernels (default: "1 2 3 4")
#   -m LIST   MPI rank counts, strong scaling, sizes of -s (default: "1 2 3 4"; "" = none)
#   -e LIST   MPI weak scaling: base sizes n, grid n x (n * ranks) (default: "2048"; "" = none)
#   -r N      timed repetitions per configuration      (default: 7)
#   -w N      untimed warm-up repetitions              (default: 1)
#   -u N      target cell updates per repetition       (default: 200000000)
#   -f        accept a non-Release or sanitized build (results flagged as such)
#
# MPI runs use the advdiff2d_mpi driver if it exists in the build directory
# (skipped with a warning otherwise), launched with
#   $MPIRUN -n <ranks> --oversubscribe --map-by core --bind-to core:overload-allowed $MPIRUN_FLAGS
# where MPIRUN defaults to mpirun and MPIRUN_FLAGS to nothing.

set -euo pipefail

build_dir=build-release
out_root=results
label=$(hostname -s 2>/dev/null || echo unknown)
sizes="128 512 2048 4096 8192"
kernels="naive weighted incremental"
parallel_kernels="omp"
threads_list="1 2 3 4"
ranks_list="1 2 3 4"
weak_sizes="2048"
reps=7
warmup=1
target_updates=200000000
force=0

while getopts "b:o:l:s:k:p:t:m:e:r:w:u:fh" opt; do
    case "$opt" in
        b) build_dir=$OPTARG ;;
        o) out_root=$OPTARG ;;
        l) label=$OPTARG ;;
        s) sizes=$OPTARG ;;
        k) kernels=$OPTARG ;;
        p) parallel_kernels=$OPTARG ;;
        t) threads_list=$OPTARG ;;
        m) ranks_list=$OPTARG ;;
        e) weak_sizes=$OPTARG ;;
        r) reps=$OPTARG ;;
        w) warmup=$OPTARG ;;
        u) target_updates=$OPTARG ;;
        f) force=1 ;;
        h) sed -n '2,25p' "$0"; exit 0 ;;
        *) sed -n '2,25p' "$0" >&2; exit 2 ;;
    esac
done

driver="$build_dir/advdiff2d"
mpi_driver="$build_dir/advdiff2d_mpi"
cache="$build_dir/CMakeCache.txt"
mpirun_bin=${MPIRUN:-mpirun}
mpirun_flags=${MPIRUN_FLAGS:-}
[[ -x "$driver" ]] || { echo "error: $driver not found or not executable" >&2; exit 1; }
[[ -f "$cache" ]] || { echo "error: $cache not found" >&2; exit 1; }

use_mpi=0
if [[ -n "$ranks_list$weak_sizes" ]]; then
    if [[ -x "$mpi_driver" ]] && command -v "$mpirun_bin" > /dev/null; then
        use_mpi=1
    else
        echo "warning: $mpi_driver or $mpirun_bin not found, MPI runs skipped" >&2
    fi
fi

cache_value() { sed -n "s/^$1:[A-Z]*=//p" "$cache" | head -n 1; }

build_type=$(cache_value CMAKE_BUILD_TYPE)
sanitize=$(cache_value ADVDIFF_SANITIZE)
if [[ "$build_type" != "Release" || "$sanitize" == "ON" ]]; then
    if [[ $force -eq 0 ]]; then
        echo "error: build type is '$build_type', sanitizers '${sanitize:-OFF}'." >&2
        echo "       Benchmark a Release build without sanitizers, or pass -f." >&2
        exit 1
    fi
    echo "warning: benchmarking a '$build_type' build (sanitizers '${sanitize:-OFF}')" >&2
fi

commit=$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
if [[ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ]]; then
    commit="${commit}-dirty"
fi

stamp=$(date -u +%Y%m%dT%H%M%SZ)
out_dir="$out_root/${stamp}_${label}"
mkdir -p "$out_dir"
raw="$out_dir/raw.csv"
env_file="$out_dir/env.txt"

mpi_command() {  # mpi_command <ranks>
    echo "$mpirun_bin -n $1 --oversubscribe --map-by core --bind-to core:overload-allowed $mpirun_flags"
}

# --- Description of the machine and the build -------------------------------
{
    echo "date_utc: $stamp"
    echo "label: $label"
    echo "commit: $commit"
    echo "uname: $(uname -srvmo)"
    echo "nproc: $(nproc)"
    echo "build_dir: $build_dir"
    for key in CMAKE_BUILD_TYPE CMAKE_CXX_COMPILER CMAKE_CXX_FLAGS CMAKE_CXX_FLAGS_RELEASE \
               ADVDIFF_SANITIZE ADVDIFF_WARNINGS_AS_ERRORS; do
        echo "$key: $(cache_value "$key")"
    done
    compiler=$(cache_value CMAKE_CXX_COMPILER)
    echo "compiler_version: $("$compiler" --version 2>/dev/null | head -n 1)"
    echo "benchmark: sizes='$sizes' kernels='$kernels' parallel_kernels='$parallel_kernels'" \
         "threads='$threads_list' ranks='$ranks_list' weak_sizes='$weak_sizes'" \
         "reps=$reps warmup=$warmup target_updates=$target_updates"
    if [[ $use_mpi -eq 1 ]]; then
        echo "mpi: $("$mpirun_bin" --version 2>/dev/null | head -n 1)"
        echo "mpi_command: $(mpi_command '<ranks>')"
    else
        echo "mpi: not used"
    fi
    echo "env: $(env | grep -E '^(OMP|GOMP|KMP|OMPI)_' | sort | tr '\n' ' ')"
    echo
    echo "--- lscpu"
    lscpu 2>/dev/null || echo "lscpu unavailable"
    echo
    echo "--- free -m"
    free -m 2>/dev/null || echo "free unavailable"
} > "$env_file"

# --- Memory bandwidth ceiling (mini-STREAM) ---------------------------------
# Measured in the same job as the kernels, once per number of workers used
# below (threads or ranks, always including 1 for the sequential kernels), so
# that the ceiling describes the machine the kernels actually ran on. STREAM
# uses OpenMP threads: for MPI runs, p threads stand for p processes.
workers=1
[[ -n "$parallel_kernels" ]] && workers="$workers $threads_list"
[[ $use_mpi -eq 1 ]] && workers="$workers $ranks_list"
stream_workers=$(printf '%s\n' $workers | sort -nu | tr '\n' ' ')
stream_bin="$build_dir/stream"
if [[ -x "$stream_bin" ]]; then
    expected_stream_header="kernel,n,threads,best_s,median_s,stream_gbs,traffic_gbs,melem_s"
    echo "label,commit,$expected_stream_header" > "$out_dir/stream.csv"
    for threads in $stream_workers; do
        echo "stream threads=$threads" >&2
        output=$(OMP_NUM_THREADS=$threads "$stream_bin")
        if [[ "$(head -n 1 <<< "$output")" != "$expected_stream_header" ]]; then
            echo "error: unexpected CSV header from $stream_bin" >&2
            exit 1
        fi
        tail -n +2 <<< "$output" | sed "s/^/$label,$commit,/" >> "$out_dir/stream.csv"
    done
else
    echo "warning: $stream_bin not found, no bandwidth ceiling measured" >&2
fi

# --- Benchmark matrix --------------------------------------------------------
expected_header="kernel,nx,ny,steps,rep,time_s,mlups,mass_rel_err"
echo "label,commit,threads,ranks,mode,$expected_header" > "$raw"

steps_for() {  # steps_for <cells per repetition>: enough steps to time reliably
    echo $(( (target_updates + $1 - 1) / $1 ))
}

# run_case <threads> <ranks> <mode> <steps> <command...>
run_case() {
    local threads=$1 ranks=$2 mode=$3 steps=$4
    shift 4
    local output header rows
    output=$(OMP_NUM_THREADS=$threads "$@" steps="$steps" \
                 reps="$reps" warmup="$warmup" output=csv)
    header=$(head -n 1 <<< "$output")
    if [[ "$header" != "$expected_header" ]]; then
        echo "error: unexpected CSV header from: $*" >&2
        echo "  got:      $header" >&2
        echo "  expected: $expected_header" >&2
        exit 1
    fi
    rows=$(tail -n +2 <<< "$output")
    if [[ $(grep -c . <<< "$rows") -ne $reps ]]; then
        echo "error: expected $reps rows from: $*" >&2
        echo "$rows" >&2
        exit 1
    fi
    sed "s/^/$label,$commit,$threads,$ranks,$mode,/" <<< "$rows" >> "$raw"
}

# Sequential kernels do not depend on the thread count: one run, 1 thread.
for kernel in $kernels; do
    for n in $sizes; do
        echo "kernel=$kernel n=$n" >&2
        run_case 1 1 strong "$(steps_for $((n * n)))" \
                 "$driver" kernel="$kernel" nx="$n" ny="$n"
    done
done

# Parallel (OpenMP) kernels: one run per thread count.
for kernel in $parallel_kernels; do
    for threads in $threads_list; do
        for n in $sizes; do
            echo "kernel=$kernel threads=$threads n=$n" >&2
            run_case "$threads" 1 strong "$(steps_for $((n * n)))" \
                     "$driver" kernel="$kernel" nx="$n" ny="$n"
        done
    done
done

if [[ $use_mpi -eq 1 ]]; then
    # Strong scaling: same grid, more ranks.
    for ranks in $ranks_list; do
        for n in $sizes; do
            echo "mpi strong ranks=$ranks n=$n" >&2
            # shellcheck disable=SC2046  # the command is split into words on purpose
            run_case 1 "$ranks" strong "$(steps_for $((n * n)))" \
                     $(mpi_command "$ranks") "$mpi_driver" nx="$n" ny="$n"
        done
    done
    # Weak scaling: each rank keeps an n x n band; the grid is n x (n * ranks).
    # The number of steps is fixed by the per-rank work, so that every run does
    # the same work per rank: ideally, the time does not change with the ranks.
    for n in $weak_sizes; do
        for ranks in $ranks_list; do
            echo "mpi weak ranks=$ranks n=$n" >&2
            # shellcheck disable=SC2046
            run_case 1 "$ranks" weak "$(steps_for $((n * n)))" \
                     $(mpi_command "$ranks") "$mpi_driver" nx="$n" ny="$((n * ranks))"
        done
    done
fi

echo "results written to $out_dir" >&2
echo "$out_dir"
