"""Issue a one-time computer code. The code is shown to the operator and is not logged."""
from __future__ import annotations

from core.wingman_fleet.assignments import AssignmentError
from core.wingman_fleet.computer_id import normalize_computer_id


def normalize_agent_id(value: str) -> str:
    return normalize_computer_id(value)


def issue_code(book, agent_id: str) -> tuple[str, str]:
    """Open the existing 300-second enrollment. This does not assign a Steam account."""
    agent_id = normalize_agent_id(agent_id)
    if book.registration_state(agent_id) == "registered":
        raise AssignmentError(f"{agent_id} уже зарегистрирован")
    return agent_id, book.open_enrollment(agent_id)


def operator_log_line(agent_id: str) -> str:
    return f"Код регистрации {agent_id} показан в панели и не записан в журнал"


def operator_notice(agent_id: str, code: str) -> str:
    return (
        f"Код для {agent_id}: {code}. "
        "Срок 300 секунд, одно использование. Введите его на этом компьютере."
    )
