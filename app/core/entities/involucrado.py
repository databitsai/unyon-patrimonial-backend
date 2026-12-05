from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional


@dataclass
class Involucrado:
    """Persona centralizada (tabla public.collaborators)."""

    id: str
    employee_number: Optional[str] = None
    first_name: str = ""
    paternal_last_name: Optional[str] = None
    maternal_last_name: Optional[str] = None
    gender: Optional[str] = None
    birth_date: Optional[date] = None
    place_of_origin: Optional[str] = None
    education_level: Optional[str] = None
    hire_date: Optional[date] = None
    previous_position: Optional[str] = None
    previous_company: Optional[str] = None
    address: Optional[str] = None
    employee_type: Optional[str] = None
    position_name: Optional[str] = None
    supervisor_name: Optional[str] = None
    people_in_charge: int = 0
    active: bool = True
    area: Optional[str] = None
    site_name: Optional[str] = None
    marital_status: Optional[str] = None
    children_summary: Optional[str] = None
    previous_period: Optional[str] = None
    previous_exit_reason: Optional[str] = None
    conflict_of_interest: Optional[str] = None
    social_networks: Optional[str] = None
    evaluations: list[dict[str, Any]] = field(default_factory=list)
    curp: Optional[str] = None
    rfc: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
