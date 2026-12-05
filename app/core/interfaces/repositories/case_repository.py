from abc import ABC, abstractmethod
from typing import List, Optional

from app.core.entities.case import Case


class AbstractCaseRepository(ABC):

    @abstractmethod
    async def get_by_id(self, case_id: str) -> Optional[Case]:
        ...

    @abstractmethod
    async def list_all(self) -> List[Case]:
        ...

    @abstractmethod
    async def save(self, case: Case) -> Case:
        ...

    @abstractmethod
    async def delete(self, case_id: str) -> None:
        ...
