"""Agent id of a physical computer. This is not a Steam account."""
from __future__ import annotations

import re

from core.wingman_fleet.assignments import AssignmentError

_AGENT = re.compile(r"pc[1-9][0-9]?")


def normalize_computer_id(value: str) -> str:
    text = str(value or "").strip().lower()
    if not _AGENT.fullmatch(text):
        raise AssignmentError("укажите agent id вида pc3")
    return text
