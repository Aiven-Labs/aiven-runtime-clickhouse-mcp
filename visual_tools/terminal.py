"""Plain-text layouts for clients that do not render MCP Apps, such as Claude Code.

Bars go inside a fenced code block so a terminal keeps them aligned; tables are markdown.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

BAR_WIDTH = 30
LABEL_WIDTH = 24
TABLE_ROWS = 20


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def short_number(n: float) -> str:
    """950, 13.4K, 21.5M, 1.4B; values under 1,000 keep up to two decimals. Abbreviated values
    always have one decimal, so a column of them lines up."""
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= limit:
            return f"{n / limit:.1f}{suffix}"
    return f"{n:.2f}".rstrip("0").rstrip(".") if isinstance(n, float) else str(n)


def bars(
    labels: Sequence[str],
    values: Sequence[float],
    fmt: Callable[[float], str] = short_number,
    top: float | None = None,
) -> str:
    """One line per value: the label, a bar scaled to the largest value (or to `top`, so several
    groups of bars can share a scale), and the formatted value."""
    if not labels:
        return ""
    labels = [label if len(label) <= LABEL_WIDTH else label[: LABEL_WIDTH - 1] + "…" for label in labels]
    width = max(len(label) for label in labels)
    top = top if top is not None else max((v for v in values if v > 0), default=0)
    lines = []
    for label, value in zip(labels, values):
        filled = 0 if value <= 0 or top == 0 else max(1, round(BAR_WIDTH * value / top))
        lines.append(f"{label:<{width}} {'█' * filled}{' ' * (BAR_WIDTH - filled)}  {fmt(value)}")
    return "\n".join(["```", *lines, "```"])


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if _is_number(value):
        text = f"{value:,}" if isinstance(value, int) else f"{value:,.2f}".rstrip("0").rstrip(".")
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def markdown_table(
    columns: Sequence[str], rows: Sequence[dict], limit: int = TABLE_ROWS, right: Sequence[str] = ()
) -> str:
    """A markdown table of the first `limit` rows; numeric columns, and those named in `right`,
    are right-aligned."""
    if not rows:
        return "No rows."
    shown = rows[:limit]

    def numeric_column(c: str) -> bool:
        present = [row.get(c) for row in shown if row.get(c) is not None]
        return bool(present) and all(_is_number(v) for v in present)

    lines = [
        "| " + " | ".join(_cell(c) for c in columns) + " |",
        "| " + " | ".join("---:" if c in right or numeric_column(c) else "---" for c in columns) + " |",
        *("| " + " | ".join(_cell(row.get(c)) for c in columns) + " |" for row in shown),
    ]
    if len(rows) > limit:
        lines.append(f"{len(rows) - limit:,} more rows not shown.")
    return "\n".join(lines)
