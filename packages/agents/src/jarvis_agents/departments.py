"""Departments and the CEO each one reports to (#51).

A department is activated on demand: nothing runs in the background, and a
department is called only when its CEO's plan names it for a task. Each has
its own actor name for the policy gate and the audit log, and its own
pinned prompt. Personal Finance and Career join in Phase 3.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Department(StrEnum):
    """Departments that exist in this phase."""

    LIFE_ADMIN = "life_admin"


@dataclass(frozen=True)
class DepartmentSpec:
    """How a department is wired."""

    department: Department
    actor: str
    prompt: str
    ceo_actor: str


PERSONAL_CEO_ACTOR = "agent:personal_ceo"

DEPARTMENTS: dict[Department, DepartmentSpec] = {
    Department.LIFE_ADMIN: DepartmentSpec(
        department=Department.LIFE_ADMIN,
        actor="agent:life_admin",
        prompt="life_admin",
        ceo_actor=PERSONAL_CEO_ACTOR,
    ),
}


def spec(department: Department) -> DepartmentSpec:
    """The wiring for ``department``."""
    return DEPARTMENTS[department]
