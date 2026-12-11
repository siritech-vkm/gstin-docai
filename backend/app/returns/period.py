"""Tax period (a calendar month). The financial year runs April to March."""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, order=True)
class Period:
    year: int
    month: int

    def __post_init__(self) -> None:
        if not 1 <= self.month <= 12:
            raise ValueError(f"invalid month {self.month}")
        if not 2017 <= self.year <= 2100:
            raise ValueError(f"invalid year {self.year}")

    @classmethod
    def of(cls, d: date) -> "Period":
        return cls(d.year, d.month)

    @property
    def mmyyyy(self) -> str:
        return f"{self.month:02d}{self.year}"

    @property
    def fy_start_year(self) -> int:
        return self.year if self.month >= 4 else self.year - 1

    def __str__(self) -> str:
        return f"{self.year}-{self.month:02d}"
