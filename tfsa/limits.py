"""Annual TFSA dollar limits (DECISIONS.md 1.1)."""

from collections.abc import Mapping
from decimal import Decimal

FIRST_YEAR = 2009

ANNUAL_LIMITS: dict[int, Decimal] = {
    **dict.fromkeys(range(2009, 2013), Decimal(5000)),
    **dict.fromkeys(range(2013, 2015), Decimal(5500)),
    2015: Decimal(10000),
    **dict.fromkeys(range(2016, 2019), Decimal(5500)),
    **dict.fromkeys(range(2019, 2023), Decimal(6000)),
    2023: Decimal(6500),
    **dict.fromkeys(range(2024, 2027), Decimal(7000)),
    2027: Decimal(7500),
}


def limit_for(year: int, limits: Mapping[int, Decimal] = ANNUAL_LIMITS) -> Decimal:
    try:
        return limits[year]
    except KeyError:
        raise ValueError(f"No TFSA limit is recorded for {year}") from None
