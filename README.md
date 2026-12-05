# cybrentq

A production-quality Cython implementation of Brent's root-finding method.
The algorithm is a faithful translation of the C routine in
`scipy/optimize/Zeros/brentq.c`: bisection guarded by inverse quadratic
interpolation, with a secant fallback and bisection used whenever an
interpolation step would not make adequate progress.

The public API mirrors the relevant subset of `scipy.optimize.brentq` and can
serve as a drop-in replacement in most code paths.

Starting with cybrentq 0.3.0, the supported Python versions are **3.13, 3.14, and
3.15**. Installing from source requires a C compiler to build the Cython extension.

## Quick start

This project uses [`uv`](https://docs.astral.sh/uv/) for environment and
dependency management, with a `Makefile` wrapping the most common commands.

```bash
# Install uv if you don't have it:
#   curl -LsSf https://astral.sh/uv/install.sh | sh   (macOS / Linux)
#   powershell -c "irm https://astral.sh/uv/install.ps1 | iex"   (Windows)

# Recommended: use the Makefile. PYTHON_VERSION=3.13 by default.
# The Cython extension is compiled during `make sync`.
make venv
make sync
```

The Makefile passes hardening flags the bare commands omit
(`--locked --refresh --all-extras --all-groups --link-mode=copy`, plus
`--seed --prompt=cybrentq` on `venv`). Read the `Makefile` for the full
invocations.

If you want a minimal install without the Makefile:

```bash
uv venv --python 3.13       # create the venv
uv sync                     # install project + default groups, compile Cython
uv sync --only-group test   # install just the test group, nothing else
uv sync --no-dev            # consumer-style install (no dev groups)
```

`uv sync` reads `pyproject.toml`, provisions a matching interpreter, builds
the C extension via the PEP 517 backend (setuptools + Cython), and writes
a `uv.lock`. Commit `uv.lock` for reproducible builds across machines.

### Editable iteration on the Cython source

`uv sync` installs the project into the managed venv. After editing
`_brentq.pyx`, re-run `uv sync --reinstall-package cybrentq` (or just
`uv sync` if you also bump the version) to force a recompile.

## Usage

```python
import math
from cybrentq import brentq

# Basic usage — finds sqrt(2)
root = brentq(lambda x: x * x - 2.0, 0.0, 2.0)

# Pass extra arguments via the args tuple
root = brentq(lambda x, target: x**3 - target, 0.0, 5.0, args=(27.0,))

# Diagnostics
root, info = brentq(lambda x: math.cos(x) - x, 0.0, 1.0, full_output=True)
print(info)
# RootResults(root=0.7390851332151559, iterations=7, function_calls=8,
#             converged=True, flag='converged')
```

### Signature

```python
brentq(
    f,                          # callable, f(x, *args) -> float
    a, b,                       # bracketing interval, f(a)*f(b) < 0
    args=(),                    # extra positional args forwarded to f
    xtol=2e-12,                 # absolute tolerance
    rtol=4*eps,                 # relative tolerance (>= 4 * machine eps)
    maxiter=100,                # iteration budget
    full_output=False,          # return RootResults alongside the root
    disp=True,                  # raise on non-convergence instead of returning a flag
) -> float | tuple[float, RootResults]
```

The return type depends on `full_output`, so `_brentq.pyi` splits it into two
overloads keyed on `Literal[True]` / `Literal[False]`. Pass `full_output=True`
as a keyword argument — the runtime accepts it positionally, but the stub only
declares the keyword form, so a type checker rejects the positional one.

### Errors

| Condition | Behaviour |
|---|---|
| `f(a)` and `f(b)` have the same sign | `ValueError` |
| `xtol <= 0`, `rtol < 4*eps`, or `maxiter < 1` | `ValueError` |
| Iteration budget exhausted and `disp=True` | `ConvergenceError` |
| Iteration budget exhausted and `disp=False` | returns the last iterate: `(root, RootResults(converged=False, flag='convergence error'))` with `full_output=True`, otherwise the bare `root` |
| User-supplied `f` raises | exception propagates unchanged |

## Tests

```bash
make test                                   # all tests
make cov                                    # coverage run (see warning below)
make report                                 # print coverage report from last run

# Direct equivalents for `make test`:
uv run pytest                               # all tests
uv run pytest tests/test_basic.py           # just behaviour / error tests
uv run pytest tests/test_against_scipy.py   # head-to-head correctness vs scipy
uv run pytest tests/test_performance.py     # perf regression guard (CI-safe)
```

### Every supported Python at once

`noxfile.py` drives pytest against 3.13 – 3.15, using uv as the venv backend
and managed Python interpreters that include the headers needed to compile the
Cython extension:

```bash
uvx nox                  # default session, every supported Python
uvx nox -s tests-3.13    # a single version
uvx nox -- -k brentq     # forward args to pytest
```

If an existing Nox environment uses a system Python without development headers,
recreate it once with `uvx nox --no-reuse-existing-virtualenvs`.

### Smoke test

`scripts/smoke.py` imports the installed package, solves for √2 and asserts the
result. It is deliberately a plain script with a module-level `assert` rather
than a pytest test, because cibuildwheel runs it as `python scripts/smoke.py`
inside each freshly built wheel's environment, where the dev dependencies do
not exist.

```bash
make smoke               # uv run --locked python scripts/smoke.py
```

> **Note on `make cov`**: the target wipes `.c`/`.so` artifacts and
> reinstalls `cybrentq` with `CYTHON_TRACE=1` so that `coverage.py` (via
> the `Cython.Coverage` plugin) can report line coverage from `_brentq.pyx`.
> The traced build is significantly slower at runtime. **After running
> `make cov`, run `make sync` before `make bench`** — otherwise the
> traced extension will skew benchmark numbers.

The scipy-comparison suite asserts that:

- both implementations report `converged=True` on every problem,
- root estimates agree to within `1e-10` relative and absolute tolerance,
- iteration counts and function-call counts match exactly (Brent's method
  is deterministic, so any divergence flags a bug in our translation).

## Benchmarks

Two scripts compare this Cython `brentq` against `scipy.optimize.brentq` and
[`pymodab`](https://pypi.org/project/pymodab/) (a C implementation of the
Modified Anderson-Björck method). One measures time; the other counts how
many times each algorithm calls `f`.

Both print their tables with [`rich`](https://pypi.org/project/rich/) when
it is installed (it is part of the `bench` dependency group) and fall back to
plain text otherwise. Pass `--plain` to force plain text, e.g. when pasting
results; the samples below are plain.

### Timing

```bash
make bench                                              # default config
make bench BENCH_ARGS="--n-calls 5000 --repeats 9"      # override args

# Direct equivalent:
uv run python benchmarks/bench_brentq.py --n-calls 5000 --repeats 9
```

Sample output from `--plain --n-calls 5000 --repeats 9` with CPython 3.13.18,
SciPy 1.18.1, and pymodab 1.2.3 on an Intel Core i9-10885H. Timings vary with
the machine, Python build, and library versions.

```
cheap f
problem                     scipy µs  cython µs  modab µs  f evals sc/cy/mb   cy/sc   mb/sc  cy/mb
--------------------------------------------------------------------------------------------------
x^2 - 2                        8.636      0.579     0.768             9/9/9  14.92x  11.24x  1.33x
x^3 - x - 2                    9.242      1.000     1.075             9/9/8   9.24x   8.60x  1.07x
cos(x) - x                     7.907      0.721     0.904             8/8/8  10.97x   8.75x  1.25x
exp(x) - 2                     9.251      0.854     0.846           10/10/8  10.84x  10.93x  0.99x
sin(x), root at pi             6.379      0.342     0.559             7/7/8  18.65x  11.41x  1.63x
(x-1)^3 (flat)               104.613     12.922     4.968        119/119/43   8.10x  21.06x  0.38x
atan(1000*(x-0.5)) (steep)    14.460      1.501     2.092          16/16/19   9.63x   6.91x  1.39x
poly degree 5                 12.504      2.132     2.060          13/13/11   5.86x   6.07x  0.97x
--------------------------------------------------------------------------------------------------
cython vs scipy: gmean 10.43x  min 5.86x  max 18.65x
modab  vs scipy: gmean 9.91x  min 6.07x  max 21.06x
cython vs modab: gmean 1.05x  min 0.38x  max 1.63x

expensive f
problem                 scipy µs  cython µs  modab µs  f evals sc/cy/mb  cy/sc  mb/sc  cy/mb
--------------------------------------------------------------------------------------------
sum of 50 sines           60.845     50.542    55.885          10/10/11  1.20x  1.09x  1.11x
IRR, 120 monthly flows   115.832    101.857    83.311           10/10/8  1.14x  1.39x  0.82x
--------------------------------------------------------------------------------------------
cython vs scipy: gmean 1.17x  min 1.14x  max 1.20x
modab  vs scipy: gmean 1.23x  min 1.09x  max 1.39x
cython vs modab: gmean 0.95x  min 0.82x  max 1.11x
noise: worst median-vs-min spread 7.0% (cos(x) - x, modab); rerun or raise --repeats if this is large
```

The ratio columns divide SciPy time by cybrentq time (`cy/sc`), SciPy time by
modab time (`mb/sc`), and modab time by cybrentq time (`cy/mb`). A value above
1 means the first solver in the column label was faster.

How the runner keeps the comparison fair:

- All solvers stop at the same accuracy: Brent's defaults (`xtol=2e-12`,
  `rtol=4*eps`), passed to modab as its `atol`/`rtol`.
- Before timing, it asserts all roots agree to within `1e-12`.
- The garbage collector is off during timed batches, the solver order rotates
  every repeat, and the minimum batch time is reported along with the worst
  median-vs-min spread so noisy runs are visible.

Reading the numbers:

- Speed comes from two independent sources: overhead per solve and the number
  of `f` evaluations. cybrentq has the lowest overhead, so it wins on cheap
  `f` when evaluation counts are close; modab wins when it needs clearly
  fewer evaluations, e.g. on multiple roots.
- Once `f` is expensive, evaluation counts decide the result and overhead
  barely matters.
- The cheap and expensive groups are summarised separately on purpose: a
  single mean over both mostly reflects how many cheap problems the list
  contains.

### Evaluation counts

```bash
make evals                                        # 300 problems per family
make evals EVALS_ARGS="--n 1000 --seed 1"         # override args
```

`benchmarks/evals_sweep.py` generates seeded random problems and counts the
calls to `f` that Brent and modab need at the same tolerances. It exits with
an error if SciPy and cybrentq disagree on call counts. This sample uses the
same environment as the timing run, with 300 problems per family and seed 0.

```
family                     n  brent mean  brent max  modab mean  modab max  mb<br  tie  mb>br  br/mb
----------------------------------------------------------------------------------------------------
polynomial, simple root  300        10.6         22         9.7         18    183   75     42  1.11x
multiple root (m=3,5)    300       108.4        122        42.2         46    300    0      0  2.50x
steep tanh (k=1..1e4)    300        12.2         19        13.2         23      2   82    216  0.92x
exponential              300        10.9         15         9.6         12    242   50      8  1.12x
IRR (12-360 flows)       300         8.9         12         8.0         10    205   88      7  1.12x
----------------------------------------------------------------------------------------------------
300 problems per family, seed=0; xtol/atol=2e-12, rtol=8.88e-16, maxiter=1000
mb<br / tie / mb>br: problems where modab needed fewer / equal / more evaluations
br/mb: median ratio of Brent to modab evaluations (>1 means modab needed fewer)
scipy vs cybrentq evaluation-count mismatches: 0
problems skipped because a solver failed: 0
```

Brent converges only linearly on multiple roots and needs more than the
default `maxiter=100` there; pass a higher `maxiter` if your functions can
have them.

These problem sets are a quick check, not a full study. For a wider
comparison across many more functions, see the
[ModAB benchmark suite](https://github.com/Proektsoft-EOOD/ModAB-Root-Finding).

## Building distributions

```bash
make build            # equivalent to: uv build
                      # produces sdist + wheel under dist/
```

## Releasing

Versions come from git tags via setuptools-scm; nothing in the repo holds a
version number. Tags are **annotated** and named `vX.Y.Z` for releases or
`vX.Y.ZrcN` for release candidates. The rc form is the PEP 440 spelling, so the
tag minus its `v` is exactly the version published on PyPI. (Older tags such as
`v0.1.4-rc1` and `v0.1.1-rc.1` predate this convention and are left as they are.)

```bash
make release/notes                     # preview notes for unreleased changes
make release VERSION=0.3.0rc1          # annotated tag on a clean main that matches origin/main
git push origin v0.3.0rc1              # starts the release workflow
```

`make release` refuses to tag a dirty tree, a branch other than `main`, a `main`
that differs from `origin/main`, or an existing tag. It never pushes.

Pushing the tag runs `.github/workflows/release.yml`:

1. **Validate** that the tag matches the naming convention, is annotated, and
   points to a commit on `main`.
2. **CI**: the full PR workflow (`make check`, tests on every Python, coverage) runs on
   the tagged commit. Nothing is built unless it passes.
3. **Build** the sdist and wheels (CPython 3.13 – 3.15; Linux x86_64/aarch64,
   macOS arm64, Windows AMD64), smoke-testing each wheel.
4. **TestPyPI**: publish, then install the exact version from it and smoke-test.
5. **PyPI**: publish after manual approval in the `pypi` environment.
6. **GitHub Release** with the built files attached and notes generated by
   [git-cliff](https://git-cliff.org/) from conventional commits. Release
   candidates are marked as pre-releases.

Release notes for a final release cover everything since the previous final
release, including its release candidates; notes for a release candidate cover
the commits since the previous tag. git-cliff is configured under
`[tool.git-cliff]` in `pyproject.toml` and pinned in the `release` dependency
group; `scripts/release_notes.sh` wraps it.

## Make targets

`make help` lists every target with a short description.

| Target | Action |
|---|---|
| `print-%` | Print a Makefile variable, e.g. `make print-PYTHON_VERSION` |
| `debug` | Print key Makefile variables (`PROJECTNAME`, `UV`, `PYTHON_VERSION`) |
| `venv` | Create the project venv via `uv venv` (`PYTHON_VERSION=3.13` by default) |
| `lock` | Resolve and write `uv.lock` (`uv lock --upgrade --resolution=highest --refresh`) |
| `relock` | Re-lock after `pyproject.toml` edits without upgrading dependencies (`uv lock`) |
| `outdated` | Show the newest release past its cooldown for each outdated dependency |
| `outdated/all` | Include releases still in their cooldown |
| `outdated/full` | Show up to five newer releases per dependency, including those in cooldown |
| `outdated/no-cooldown` | Preview the lockfile upgrades uv would make with cooldowns disabled |
| `sync` | Sync the venv with `uv.lock` (all groups + extras) |
| `test` | Run the test suite without coverage |
| `cov` / `test/cov` | Recompile extension with `CYTHON_TRACE=1` and run under `coverage.py` (no pytest-cov). Run `make sync` afterward to restore the fast build. |
| `report` / `cov/report` | Print the coverage report from the last `make cov` |
| `bench` | Run the timing benchmark (override args via `BENCH_ARGS=…`) |
| `evals` | Count `f` evaluations, Brent vs modab, over generated problems (override args via `EVALS_ARGS=…`) |
| `smoke` | Import-and-solve smoke test against the installed package |
| `lint` / `lint/check` | Read-only `ruff check` |
| `lint/fix` | **Rewrites files** — `ruff check --fix` |
| `fmt` / `fmt/check` | Read-only `ruff format --check` |
| `fmt/fix` | **Rewrites files** — `ruff format` |
| `typecheck` | Read-only `pyrefly check` over the project; warnings fail too |
| `check` | `lint/check` + `fmt/check` + `typecheck` (CI-safe) |
| `build` / `dist` | Build sdist + wheel into `dist/` |
| `release/notes` | Print release notes for unreleased changes, or for `TAG=vX.Y.Z` |
| `release` | Create annotated tag `vVERSION` on a clean, pushed `main` (`VERSION=X.Y.Z` or `X.Y.ZrcN`); does not push |
| `clean` | Remove build artifacts and coverage data |

Bare `lint` and `fmt` are intentionally read-only; mutation requires the
explicit `/fix` variant so typos don't rewrite the tree.

## Linting and formatting

The project pins [ruff](https://docs.astral.sh/ruff/) (configuration in
`pyproject.toml` under `[tool.ruff]`). Enabled rule families:

| Code | Family |
|---|---|
| `E` / `W` | pycodestyle errors / warnings |
| `F` | pyflakes (unused imports, undefined names) |
| `I` | isort |
| `N` | pep8-naming |
| `UP` | pyupgrade |
| `C90` | mccabe complexity (`max-complexity = 10`) |
| `A` | flake8-builtins (shadowing) |
| `B` | flake8-bugbear |
| `PERF` | perflint |
| `PT` | flake8-pytest-style |
| `RUF` | ruff-native rules |
| `SIM` | flake8-simplify |
| `TRY` | tryceratops (exception hygiene) |

Ruff lints `.py` files only — `_brentq.pyx` is outside the ruff scope.

```bash
make check            # lint + format + type check, no mutations (use this in CI)
make lint/fix         # rewrites files: ruff check --fix
make fmt/fix          # rewrites files: ruff format
```

## Type checking

The project pins [pyrefly](https://pyrefly.org/) and configures the `strict`
preset in `pyproject.toml` under `[tool.pyrefly]`.

```bash
make typecheck        # uv run --locked pyrefly check --min-severity warn
```

`--min-severity warn` makes warnings fail the check, not just errors. The
pre-commit hook passes the same flag, so `make check`, local hooks, and CI
agree.

Two deliberate relaxations:

- `tests/**` disables `implicit-any-parameter` and `implicit-any-lambda`.
  `brentq` takes `Callable[..., float]` (it has to — `args` is forwarded to
  `f`), so the bare lambdas the tests pass in cannot have inferable parameter
  types. Every other `strict` check still applies to tests.
- `setup.py` and `noxfile.py` are excluded: tooling scripts, not shipped
  code. nox runs via `uvx` and is not installed in the project venv.

`search-path` adds `benchmarks/` next to `src/` so the benchmark scripts can
import their shared `_report` module.

Like ruff, pyrefly does not read `_brentq.pyx`. The type contract for the
extension lives entirely in `_brentq.pyi`, so a change to the `.pyx` signature
has to be mirrored there by hand.

## Pre-commit hooks

`prek.toml` runs the pre-commit-hooks basics, ruff lint and format checks,
and pyrefly as optional local git hooks via [prek](https://github.com/j178/prek),
plus commitlint on the commit message to enforce
[Conventional Commits](https://www.conventionalcommits.org/).
CI runs `make check` on Python 3.13 in the lint job.

```bash
uvx prek install
uvx prek run --all-files      # run everything now
```

The Ruff and Pyrefly hooks use `repo = "local"` and run through
`uv run --locked --group dev`, so their versions come from `uv.lock` and an
outdated lockfile fails the check. Pyrefly checks the whole project with
`--summarize-errors --min-severity warn` when Python files, `pyproject.toml`, or
`uv.lock` change.

## Layout

```
src/cybrentq/
  _brentq.pyx           # the algorithm
  _brentq.pyi           # type stubs for IDEs and pyrefly
  __init__.py           # re-exports brentq, RootResults, ConvergenceError
  py.typed              # PEP 561 marker
tests/
  conftest.py           # shared fixture: 11 canonical root-finding problems
  test_basic.py         # behaviour, error paths, edge cases
  test_against_scipy.py # parity vs scipy
  test_performance.py   # perf regression guard
benchmarks/
  _report.py            # table output (rich if installed, plain text otherwise)
  bench_brentq.py       # speed comparison vs scipy and pymodab
  evals_sweep.py        # f-evaluation counts, Brent vs modab
scripts/
  smoke.py              # import-and-solve check, also run by cibuildwheel
  release_notes.sh      # release notes via git-cliff (make release/notes, CI)
setup.py                # Extension + cythonize; the PEP 517 backend calls it
noxfile.py              # pytest across Python 3.13 - 3.15 via `uvx nox`
Makefile                # venv, sync, test, cov, bench, evals, lint, fmt, typecheck, build
pyproject.toml          # project metadata + ruff/pyrefly/coverage/pytest config
prek.toml              # optional local git hooks
```

## License

MIT — see [`LICENSE`](LICENSE).
