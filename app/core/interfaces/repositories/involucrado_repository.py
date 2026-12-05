from abc import ABC, abstractmethod
from typing import Any, List, Optional

from app.core.entities.involucrado import Involucrado


class AbstractInvolucradoRepository(ABC):

    @abstractmethod
    def list_all(self, q: Optional[str] = None) -> List[Involucrado]:
        ...

    @abstractmethod
    def get_by_id(self, involucrado_id: str) -> Optional[Involucrado]:
        ...

    @abstractmethod
    def create(self, payload: dict[str, Any]) -> Involucrado:
        ...

    @abstractmethod
    def link_to_case(
        self,
        case_id: str,
        collaborator_id: str,
        role_code: str,
        *,
        is_primary: bool = False,
    ) -> dict[str, Any]:
        ...

    @abstractmethod
    def validation_summary_by_collaborator_ids(
        self, collaborator_ids: List[str]
    ) -> dict[str, dict[str, int]]:
        """Return {collaborator_id: {total, validados, pendientes, rechazados}}."""
        ...
