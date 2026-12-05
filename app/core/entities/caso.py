from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass
class Caso:
    """Caso de investigación (tabla public.cases)."""

    id: str
    case_number: str = ""
    case_name: str = ""
    employee_number_ref: Optional[str] = None
    status: str = "ACTIVE"
    reviewer_user_id: Optional[str] = None
    case_type_id: Optional[int] = None
    priority_id: Optional[int] = None
    description: Optional[str] = None
    progress: int = 0
    created_by: Optional[str] = None
    linked_reports_count: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    archived_at: Optional[datetime] = None
    # Joins / derivados
    type_name: Optional[str] = None
    type_code: Optional[str] = None
    priority_name: Optional[str] = None
    priority_code: Optional[str] = None
    reviewer_name: Optional[str] = None
    created_by_name: Optional[str] = None
    collaborator_name: Optional[str] = None
