"""Benchmark ``cybrentq.brentq`` against ``scipy.optimize.brentq`` and ``pymodab.find_root``.

Run with ``python benchmarks/bench_brentq.py``; see ``--help`` for the knobs.

For each problem we:

  1. Check that all three solvers agree on the root to within ``1e-12``.
  2. Count how many times each solver evaluates ``f``, so a speed difference can be
     attributed to per-call overhead or to the algorithm needing fewer evaluations.
  3. Warm up each solver, then time ``N`` solves per batch with ``time.perf_counter_ns``
     and the garbage collector disabled (as ``timeit`` does).
  4. Repeat ``--repeats`` times, rotating the solver order every repeat so CPU
     frequency or thermal drift does not favour a fixed position, and report the
     **minimum** batch time. The noise floor is one-sided, so the minimum is the most
     stable estimate; the median spread is printed so noisy runs are visible.

Brent (scipy and cybrentq) runs at its defaults: ``xtol=2e-12``, ``rtol=4*eps``. modab
defaults to ``atol=rtol=1e-14``, so it is given Brent's tolerances to make every solver
stop at the same accuracy.

Problems are split into cheap ``f`` (solver overhead dominates) and expensive ``f``
(evaluating ``f`` dominates). Speedups are summarised per group, because a single
mean over both mostly reflects how many cheap problems the list happens to contain.
"""

from __future__ import annotations

import argparse
import gc
import math
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

from _report import Column, print_table
from pymodab import find_root as modab_find_root
from scipy.optimize import brentq as scipy_brentq

from cybrentq import brentq as cy_brentq

ObjFn = Callable[[float], float]
Problem = tuple[str, ObjFn, float, float, int]
Solve = Callable[[ObjFn, float, float, int], float]
Batch = Callable[[ObjFn, float, float, int, int], None]

DEFAULT_MAXITER = 100
MODAB_ATOL = 2e-12
MODAB_RTOL = 4 * sys.float_info.epsilon


CHEAP_PROBLEMS: list[Problem] = [
    ("x^2 - 2", lambda x: x * x - 2.0, 0.0, 2.0, DEFAULT_MAXITER),
    ("x^3 - x - 2", lambda x: x**3 - x - 2.0, 1.0, 2.0, DEFAULT_MAXITER),
    ("cos(x) - x", lambda x: math.cos(x) - x, 0.0, 1.0, DEFAULT_MAXITER),
    ("exp(x) - 2", lambda x: math.exp(x) - 2.0, 0.0, 2.0, DEFAULT_MAXITER),
    ("sin(x), root at pi", math.sin, 3.0, 4.0, DEFAULT_MAXITER),
    # Brent converges only linearly on a triple root and needs ~118 iterations here.
    ("(x-1)^3 (flat)", lambda x: (x - 1.0) ** 3, 0.0, 2.3, 200),
    (
        "atan(1000*(x-0.5)) (steep)",
        lambda x: math.atan(1000.0 * (x - 0.5)),
        0.0,
        1.3,
        DEFAULT_MAXITER,
    ),
    ("poly degree 5", lambda x: x**5 - 3.0 * x**3 + x - 1.0, 0.0, 2.0, DEFAULT_MAXITER),
]

EXPENSIVE_PROBLEMS: list[Problem] = [
    (
        "sum of 50 sines",
        lambda x: sum(math.sin(k * x) / k for k in range(1, 51)) - 0.5,
        0.5,
        3.0,
        DEFAULT_MAXITER,
    ),
    (
        "IRR, 120 monthly flows",
        lambda r: sum(1_100.0 / (1.0 + r) ** k for k in range(1, 121)) - 100_000.0,
        1e-6,
        0.05,
        DEFAULT_MAXITER,
    ),
]


def _scipy_solve(f: ObjFn, a: float, b: float, maxiter: int) -> float:
    return scipy_brentq(f, a, b, maxiter=maxiter)


def _cy_solve(f: ObjFn, a: float, b: float, maxiter: int) -> float:
    return cy_brentq(f, a, b, maxiter=maxiter)


def _modab_solve(f: ObjFn, a: float, b: float, maxiter: int) -> float:
    return modab_find_root(f, a, b, MODAB_ATOL, MODAB_RTOL, maxiter)


# modab's keyword parsing costs ~0.25 µs per call, so its options are passed positionally.
# Each batch calls its solver inline: routing through _*_solve would add a Python frame
# per solve, which is a sizeable fraction of a sub-microsecond cybrentq solve.
def _scipy_batch(f: ObjFn, a: float, b: float, maxiter: int, n: int) -> None:
    for _ in range(n):
        scipy_brentq(f, a, b, maxiter=maxiter)


def _cy_batch(f: ObjFn, a: float, b: float, maxiter: int, n: int) -> None:
    for _ in range(n):
        cy_brentq(f, a, b, maxiter=maxiter)


def _modab_batch(f: ObjFn, a: float, b: float, maxiter: int, n: int) -> None:
    for _ in range(n):
        modab_find_root(f, a, b, MODAB_ATOL, MODAB_RTOL, maxiter)


@dataclass(frozen=True)
class Solver:
    label: str
    solve: Solve
    batch: Batch


SOLVERS: list[Solver] = [
    Solver("scipy", _scipy_solve, _scipy_batch),
    Solver("cython", _cy_solve, _cy_batch),
    Solver("modab", _modab_solve, _modab_batch),
]


@dataclass
class Result:
    name: str
    per_call_us: dict[str, float]
    evals: dict[str, int]
    spread: dict[str, float]

    def speedup(self, slow: str, fast: str) -> float:
        return self.per_call_us[slow] / self.per_call_us[fast]


def _count_evals(solver: Solver, f: ObjFn, a: float, b: float, maxiter: int) -> int:
    calls = 0

    def counted(x: float) -> float:
        nonlocal calls
        calls += 1
        return f(x)

    solver.solve(counted, a, b, maxiter)
    return calls


def _verify_agreement(name: str, f: ObjFn, a: float, b: float, maxiter: int) -> None:
    roots = {s.label: s.solve(f, a, b, maxiter) for s in SOLVERS}
    ref = roots["scipy"]
    for label, root in roots.items():
        if not math.isclose(root, ref, rel_tol=1e-12, abs_tol=1e-12):
            raise AssertionError(
                f"{name}: {label}/scipy disagree ({label}={root!r}, scipy={ref!r})"
            )


def _bench_problem(problem: Problem, n_calls: int, repeats: int, warmup: int) -> Result:
    name, f, a, b, maxiter = problem
    _verify_agreement(name, f, a, b, maxiter)
    evals = {s.label: _count_evals(s, f, a, b, maxiter) for s in SOLVERS}

    for s in SOLVERS:
        s.batch(f, a, b, maxiter, warmup)

    times_ns: dict[str, list[int]] = {s.label: [] for s in SOLVERS}
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for rep in range(repeats):
            shift = rep % len(SOLVERS)
            for s in SOLVERS[shift:] + SOLVERS[:shift]:
                t0 = time.perf_counter_ns()
                s.batch(f, a, b, maxiter, n_calls)
                times_ns[s.label].append(time.perf_counter_ns() - t0)
    finally:
        if gc_was_enabled:
            gc.enable()

    return Result(
        name=name,
        per_call_us={k: min(v) / n_calls / 1000.0 for k, v in times_ns.items()},
        evals=evals,
        spread={k: statistics.median(v) / min(v) - 1.0 for k, v in times_ns.items()},
    )


def _gmean(values: list[float]) -> float:
    return math.exp(sum(math.log(v) for v in values) / len(values))


def _print_group(title: str, results: list[Result], *, plain: bool) -> None:
    columns = [
        Column("problem", justify="left"),
        Column("scipy µs"),
        Column("cython µs"),
        Column("modab µs"),
        Column("f evals sc/cy/mb"),
        Column("cy/sc", ratio=True),
        Column("mb/sc", ratio=True),
        Column("cy/mb", ratio=True),
    ]
    rows = [
        [
            r.name,
            f"{r.per_call_us['scipy']:.3f}",
            f"{r.per_call_us['cython']:.3f}",
            f"{r.per_call_us['modab']:.3f}",
            "/".join(str(r.evals[s.label]) for s in SOLVERS),
            f"{r.speedup('scipy', 'cython'):.2f}x",
            f"{r.speedup('scipy', 'modab'):.2f}x",
            f"{r.speedup('modab', 'cython'):.2f}x",
        ]
        for r in results
    ]
    footer: list[str] = []
    for label, slow, fast in (
        ("cython vs scipy", "scipy", "cython"),
        ("modab  vs scipy", "scipy", "modab"),
        ("cython vs modab", "modab", "cython"),
    ):
        speedups = [r.speedup(slow, fast) for r in results]
        footer.append(
            f"{label}: gmean {_gmean(speedups):.2f}x  "
            f"min {min(speedups):.2f}x  max {max(speedups):.2f}x"
        )
    print_table(title, columns, rows, footer, plain=plain)


def run(n_calls: int, repeats: int, warmup: int, *, plain: bool = False) -> None:
    print(
        f"Benchmarking cybrentq vs scipy.optimize.brentq vs pymodab.find_root\n"
        f"(N={n_calls} solves/batch, {repeats} repeats, {warmup} warmup solves; "
        f"modab atol={MODAB_ATOL:g}, rtol={MODAB_RTOL:.3g} to match Brent)\n"
    )
    results: list[Result] = []
    for title, problems in (("cheap f", CHEAP_PROBLEMS), ("expensive f", EXPENSIVE_PROBLEMS)):
        group = [_bench_problem(p, n_calls, repeats, warmup) for p in problems]
        _print_group(title, group, plain=plain)
        results.extend(group)

    worst = max(
        ((r.spread[s.label], r.name, s.label) for r in results for s in SOLVERS),
        key=lambda t: t[0],
    )
    print(
        f"noise: worst median-vs-min spread {worst[0]:.1%} ({worst[1]}, {worst[2]}); "
        f"rerun or raise --repeats if this is large"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--n-calls", type=int, default=2000, help="solves per timed batch (default: 2000)"
    )
    parser.add_argument(
        "--repeats", type=int, default=7, help="how many timed batches to run (default: 7)"
    )
    parser.add_argument(
        "--warmup", type=int, default=10, help="warmup solves before timing (default: 10)"
    )
    parser.add_argument(
        "--plain", action="store_true", help="plain-text tables even if rich is installed"
    )
    args = parser.parse_args()
    run(n_calls=args.n_calls, repeats=args.repeats, warmup=args.warmup, plain=args.plain)


if __name__ == "__main__":
    main()
