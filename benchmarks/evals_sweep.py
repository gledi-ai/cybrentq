"""Compare how many ``f`` evaluations Brent and modab need, over generated problems.

Run with ``python benchmarks/evals_sweep.py``; see ``--help`` for the knobs.

``bench_brentq.py`` times a handful of hand-picked problems. This script answers a
different question, "which algorithm converges in fewer steps?", by counting calls to
``f`` over a few hundred seeded random problems per family. Nothing is timed, so the
result does not depend on the machine.

Brent is counted through both ``cybrentq.brentq`` and ``scipy.optimize.brentq``; the
two must make the same number of calls, and any mismatch is reported. Both solvers run
at Brent's default tolerances (``xtol=2e-12``, ``rtol=4*eps``) with a high iteration cap
so slow convergence shows up as a large count instead of a failure.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
from collections.abc import Callable
from dataclasses import dataclass

from _report import Column, print_table
from pymodab import find_root as modab_find_root
from scipy.optimize import brentq as scipy_brentq

from cybrentq import brentq as cy_brentq

ObjFn = Callable[[float], float]
Case = tuple[ObjFn, float, float]
Family = tuple[str, Callable[[random.Random], Case]]

XTOL = 2e-12
RTOL = 4 * sys.float_info.epsilon
MAXITER = 1000


def _bracket(
    rng: random.Random, root: float, left_gap: float, right_gap: float
) -> tuple[float, float]:
    """Pick an asymmetric bracket around ``root`` that stays inside the given gaps."""
    return (
        root - rng.uniform(0.05, 0.95) * left_gap,
        root + rng.uniform(0.05, 0.95) * right_gap,
    )


def _simple_poly(rng: random.Random) -> Case:
    roots = sorted(rng.uniform(-5.0, 5.0) for _ in range(rng.randint(2, 7)))
    i = rng.randrange(len(roots))
    left = roots[i] - roots[i - 1] if i > 0 else 2.0
    right = roots[i + 1] - roots[i] if i + 1 < len(roots) else 2.0
    a, b = _bracket(rng, roots[i], left, right)

    def f(x: float) -> float:
        return math.prod(x - r for r in roots)

    return (f, a, b)


def _multiple_root(rng: random.Random) -> Case:
    root = rng.uniform(-3.0, 3.0)
    m = rng.choice((3, 5))
    c = rng.uniform(0.1, 2.0)
    a, b = _bracket(rng, root, 2.0, 2.0)

    def f(x: float) -> float:
        return (x - root) ** m * (1.0 + c * x * x)

    return (f, a, b)


def _steep(rng: random.Random) -> Case:
    root = rng.uniform(-1.0, 1.0)
    k = 10.0 ** rng.uniform(0.0, 4.0)
    a, b = _bracket(rng, root, 1.0, 1.0)

    def f(x: float) -> float:
        return math.tanh(k * (x - root))

    return (f, a, b)


def _exponential(rng: random.Random) -> Case:
    k = rng.uniform(0.5, 5.0)
    c = rng.uniform(0.5, 50.0)
    root = math.log(c) / k
    a, b = _bracket(rng, root, 2.0, 2.0)

    def f(x: float) -> float:
        return math.exp(k * x) - c

    return (f, a, b)


def _irr(rng: random.Random) -> Case:
    n = rng.randint(12, 360)
    payment = rng.uniform(100.0, 5_000.0)
    rate = rng.uniform(0.0005, 0.02)
    principal = payment * (1.0 - (1.0 + rate) ** -n) / rate
    a, b = _bracket(rng, rate, rate - 1e-7, 0.05)

    def f(r: float) -> float:
        return sum(payment / (1.0 + r) ** k for k in range(1, n + 1)) - principal

    return (f, a, b)


FAMILIES: list[Family] = [
    ("polynomial, simple root", _simple_poly),
    ("multiple root (m=3,5)", _multiple_root),
    ("steep tanh (k=1..1e4)", _steep),
    ("exponential", _exponential),
    ("IRR (12-360 flows)", _irr),
]


def _count(solve: Callable[[ObjFn, float, float], float], f: ObjFn, a: float, b: float) -> int:
    calls = 0

    def counted(x: float) -> float:
        nonlocal calls
        calls += 1
        return f(x)

    root = solve(counted, a, b)
    if math.isnan(root):
        raise RuntimeError("solver returned NaN")
    return calls


def _brent_cy(f: ObjFn, a: float, b: float) -> float:
    return cy_brentq(f, a, b, xtol=XTOL, rtol=RTOL, maxiter=MAXITER)


def _brent_scipy(f: ObjFn, a: float, b: float) -> float:
    return scipy_brentq(f, a, b, xtol=XTOL, rtol=RTOL, maxiter=MAXITER)


def _modab(f: ObjFn, a: float, b: float) -> float:
    return modab_find_root(f, a, b, XTOL, RTOL, MAXITER)


@dataclass
class FamilyStats:
    name: str
    brent: list[int]
    modab: list[int]
    scipy_mismatches: int
    failures: int

    def row(self) -> list[str]:
        pairs = list(zip(self.brent, self.modab, strict=True))
        return [
            self.name,
            str(len(pairs)),
            f"{statistics.mean(self.brent):.1f}",
            str(max(self.brent)),
            f"{statistics.mean(self.modab):.1f}",
            str(max(self.modab)),
            str(sum(m < b for b, m in pairs)),
            str(sum(m == b for b, m in pairs)),
            str(sum(m > b for b, m in pairs)),
            f"{statistics.median(b / m for b, m in pairs):.2f}x",
        ]


def _run_family(name: str, make: Callable[[random.Random], Case], n: int, seed: int) -> FamilyStats:
    rng = random.Random(f"{seed}:{name}")
    stats = FamilyStats(name=name, brent=[], modab=[], scipy_mismatches=0, failures=0)
    for _ in range(n):
        f, a, b = make(rng)
        try:
            brent = _count(_brent_cy, f, a, b)
            modab = _count(_modab, f, a, b)
            scipy = _count(_brent_scipy, f, a, b)
        except (RuntimeError, ValueError):
            stats.failures += 1
            continue
        stats.brent.append(brent)
        stats.modab.append(modab)
        stats.scipy_mismatches += scipy != brent
    return stats


def run(n: int, seed: int, *, plain: bool = False) -> None:
    all_stats = [_run_family(name, make, n, seed) for name, make in FAMILIES]
    columns = [
        Column("family", justify="left"),
        Column("n"),
        Column("brent mean"),
        Column("brent max"),
        Column("modab mean"),
        Column("modab max"),
        Column("mb<br"),
        Column("tie"),
        Column("mb>br"),
        Column("br/mb", ratio=True),
    ]
    print_table(
        "f evaluations: Brent (cybrentq) vs modab",
        columns,
        [stats.row() for stats in all_stats],
        [
            f"{n} problems per family, seed={seed}; "
            f"xtol/atol={XTOL:g}, rtol={RTOL:.3g}, maxiter={MAXITER}",
            "mb<br / tie / mb>br: problems where modab needed fewer / equal / more evaluations",
            "br/mb: median ratio of Brent to modab evaluations (>1 means modab needed fewer)",
        ],
        plain=plain,
    )

    mismatches = sum(s.scipy_mismatches for s in all_stats)
    failures = sum(s.failures for s in all_stats)
    print(f"scipy vs cybrentq evaluation-count mismatches: {mismatches}")
    print(f"problems skipped because a solver failed: {failures}")
    if mismatches:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=300, help="problems per family (default: 300)")
    parser.add_argument("--seed", type=int, default=0, help="random seed (default: 0)")
    parser.add_argument(
        "--plain", action="store_true", help="plain-text tables even if rich is installed"
    )
    args = parser.parse_args()
    run(n=args.n, seed=args.seed, plain=args.plain)


if __name__ == "__main__":
    main()
