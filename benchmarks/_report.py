"""Table output for the benchmark scripts: rich when installed, plain text otherwise."""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

HAS_RICH = importlib.util.find_spec("rich") is not None


@dataclass(frozen=True)
class Column:
    """A table column; ``ratio`` columns hold ``"1.23x"`` cells, coloured by side of 1."""

    header: str
    justify: Literal["left", "right"] = "right"
    ratio: bool = False


def print_table(
    title: str,
    columns: Sequence[Column],
    rows: Sequence[Sequence[str]],
    footer: Sequence[str] = (),
    *,
    plain: bool = False,
) -> None:
    """Print ``rows`` under ``title``, with ``footer`` lines below the table."""
    if HAS_RICH and not plain:
        _print_rich(title, columns, rows, footer)
    else:
        _print_plain(title, columns, rows, footer)


def _print_plain(
    title: str, columns: Sequence[Column], rows: Sequence[Sequence[str]], footer: Sequence[str]
) -> None:
    widths = [
        max([len(col.header), *(len(row[i]) for row in rows)]) for i, col in enumerate(columns)
    ]

    def line(cells: Sequence[str]) -> str:
        return "  ".join(
            cell.ljust(w) if col.justify == "left" else cell.rjust(w)
            for cell, col, w in zip(cells, columns, widths, strict=True)
        )

    header = line([col.header for col in columns])
    rule = "-" * len(header)
    print(title)
    print(header)
    print(rule)
    for row in rows:
        print(line(row))
    print(rule)
    for text in footer:
        print(text)
    print()


def _print_rich(
    title: str, columns: Sequence[Column], rows: Sequence[Sequence[str]], footer: Sequence[str]
) -> None:
    from rich import box
    from rich.console import Console
    from rich.table import Table
    from rich.text import Text

    table = Table(
        title=title,
        title_justify="left",
        title_style="bold",
        caption="\n".join(footer) or None,
        caption_justify="left",
        box=box.SIMPLE_HEAD,
    )
    for col in columns:
        table.add_column(col.header, justify=col.justify, no_wrap=True)
    for row in rows:
        table.add_row(
            *(
                Text(cell, style=_ratio_style(cell) if col.ratio else "")
                for cell, col in zip(row, columns, strict=True)
            )
        )
    Console().print(table)
    print()


def _ratio_style(cell: str) -> str:
    value = float(cell.rstrip("x"))
    return "green" if value > 1.0 else "red" if value < 1.0 else ""
