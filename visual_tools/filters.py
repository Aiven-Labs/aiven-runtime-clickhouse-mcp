"""Dashboard filters: validated before they become SQL conditions on the hourly rollup.

Values arrive from the model and from the dashboard's dropdowns, so every one is checked against a
fixed list or a strict pattern; nothing else reaches the query text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Names shown to users, and the payment_type enum value each one selects.
PAYMENT_TYPES = {"cash": "cash", "credit": "credit", "free": "no_charge", "dispute": "dispute", "unknown": "unknown"}
DAYS = ("all", "weekdays", "weekends")
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


@dataclass(frozen=True)
class Filters:
    start: str | None = None
    end: str | None = None
    payment: str = "all"
    days: str = "all"

    def __post_init__(self) -> None:
        # Empty strings mean no filter, as an unset dropdown or argument would.
        for name, default in (("start", None), ("end", None), ("payment", "all"), ("days", "all")):
            if getattr(self, name) == "":
                object.__setattr__(self, name, default)
        for name in ("start", "end"):
            value = getattr(self, name)
            if value is not None and not MONTH.fullmatch(value):
                raise ValueError(f"{name} must be a month as YYYY-MM, such as 2010-01; got {value!r}.")
        if self.start and self.end and self.start > self.end:
            raise ValueError(f"The start month {self.start} is after the end month {self.end}.")
        if self.payment != "all" and self.payment not in PAYMENT_TYPES:
            raise ValueError(f"payment must be one of all, {', '.join(PAYMENT_TYPES)}; got {self.payment!r}.")
        if self.days not in DAYS:
            raise ValueError(f"days must be one of {', '.join(DAYS)}; got {self.days!r}.")

    @property
    def active(self) -> bool:
        return bool(self.conditions())

    def conditions(self, day: str = "day") -> list[str]:
        """SQL conditions; `day` is the expression for a trip's date in the table being read."""
        conditions = []
        if self.start:
            conditions.append(f"{day} >= toDate('{self.start}-01')")
        if self.end:
            conditions.append(f"{day} < addMonths(toDate('{self.end}-01'), 1)")
        if self.payment != "all":
            conditions.append(f"payment_type = '{PAYMENT_TYPES[self.payment]}'")
        if self.days == "weekdays":
            conditions.append(f"toDayOfWeek({day}) <= 5")
        elif self.days == "weekends":
            conditions.append(f"toDayOfWeek({day}) >= 6")
        return conditions

    def describe(self) -> str:
        """The active filters in words, such as "credit trips, weekends only, 2010-01 to 2010-06"."""
        parts = []
        if self.payment != "all":
            parts.append(f"{self.payment} trips")
        if self.days != "all":
            parts.append(f"{self.days} only")
        if self.start and self.end:
            parts.append(f"{self.start} to {self.end}")
        elif self.start:
            parts.append(f"from {self.start}")
        elif self.end:
            parts.append(f"up to {self.end}")
        return ", ".join(parts)
