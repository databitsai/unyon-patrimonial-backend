from dataclasses import dataclass, field
from typing import Optional
import uuid


@dataclass
class Case:
    """Investigation case."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    title: str = ""
    description: str = ""
    status: str = "open"
    complainant_id: Optional[str] = None
    respondent_id: Optional[str] = None
