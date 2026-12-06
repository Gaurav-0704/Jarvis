"""Departments and the CEO each one reports to (#51, #134).

A department is activated on demand: nothing runs in the background, and a
department is called only when its CEO's plan names it for a task. Each has
its own actor name for the policy gate and the audit log, and its own
pinned prompt. A CEO can only activate its own departments: the plan
schema each CEO answers with lists only those (:func:`of`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Ceo(StrEnum):
    """Which CEO owns a task (stored on the task, fixed when it starts)."""

    PERSONAL = "personal"
    BUSINESS = "business"
    # Not a CEO: the Engineering department reports to Jarvis (master brief
    # section 7). Its tasks are owned by it directly (Phase 7, #209).
    ENGINEERING = "engineering"


class Department(StrEnum):
    """Departments that exist in this phase."""

    LIFE_ADMIN = "life_admin"
    PERSONAL_FINANCE = "personal_finance"  # Phase 3 slice 5: bills, orders
    CAREER = "career"  # Phase 3 slice 5: job search, applications
    STRATEGY_RESEARCH = "strategy_research"
    MARKETING_CONTENT = "marketing_content"
    ENGINEERING = "engineering"


@dataclass(frozen=True)
class DepartmentSpec:
    """How a department is wired."""

    department: Department
    actor: str
    prompt: str
    ceo_actor: str
    ceo: Ceo = Ceo.PERSONAL


PERSONAL_CEO_ACTOR = "agent:personal_ceo"
BUSINESS_CEO_ACTOR = "agent:business_ceo"
ENGINEERING_REVIEW_ACTOR = "agent:engineering_review"

DEPARTMENTS: dict[Department, DepartmentSpec] = {
    Department.LIFE_ADMIN: DepartmentSpec(
        department=Department.LIFE_ADMIN,
        actor="agent:life_admin",
        prompt="life_admin",
        ceo_actor=PERSONAL_CEO_ACTOR,
    ),
    Department.PERSONAL_FINANCE: DepartmentSpec(
        department=Department.PERSONAL_FINANCE,
        actor="agent:personal_finance",
        prompt="personal_finance",
        ceo_actor=PERSONAL_CEO_ACTOR,
    ),
    Department.CAREER: DepartmentSpec(
        department=Department.CAREER,
        actor="agent:career",
        prompt="career",
        ceo_actor=PERSONAL_CEO_ACTOR,
    ),
    Department.STRATEGY_RESEARCH: DepartmentSpec(
        department=Department.STRATEGY_RESEARCH,
        actor="agent:strategy_research",
        prompt="strategy_research",
        ceo_actor=BUSINESS_CEO_ACTOR,
        ceo=Ceo.BUSINESS,
    ),
    Department.MARKETING_CONTENT: DepartmentSpec(
        department=Department.MARKETING_CONTENT,
        actor="agent:marketing_content",
        prompt="marketing_content",
        ceo_actor=BUSINESS_CEO_ACTOR,
        ceo=Ceo.BUSINESS,
    ),
    Department.ENGINEERING: DepartmentSpec(
        department=Department.ENGINEERING,
        actor="agent:engineering",
        prompt="engineering",
        ceo_actor=ENGINEERING_REVIEW_ACTOR,
        ceo=Ceo.ENGINEERING,
    ),
}


def spec(department: Department) -> DepartmentSpec:
    """The wiring for ``department``."""
    return DEPARTMENTS[department]


def of(ceo: Ceo) -> tuple[Department, ...]:
    """The departments ``ceo`` may activate, in a stable order."""
    return tuple(d for d, s in DEPARTMENTS.items() if s.ceo is ceo)
