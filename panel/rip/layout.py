"""Width decisions for the overview. Widths are the content frame, in pixels."""
from __future__ import annotations


def metric_columns(width: int) -> int:
    return 4 if width >= 860 else 2


def card_columns(width: int) -> int:
    return 2 if width >= 820 else 1


def notice_stacks(width: int) -> bool:
    return width < 760


def section_columns(width: int) -> int:
    """Accounts and lobby stay on their own rows so neither column is squeezed."""
    return 1


def chip_columns(width: int) -> int:
    return 3 if width >= 420 else 1
