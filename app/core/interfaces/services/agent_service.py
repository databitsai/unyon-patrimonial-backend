from abc import ABC, abstractmethod
from typing import Any, Dict


class AbstractAgentService(ABC):

    @abstractmethod
    async def run_investigation(self, case_id: str, context: Dict[str, Any]) -> Dict[str, Any]:
        ...

    @abstractmethod
    async def get_analysis(self, case_id: str) -> Dict[str, Any]:
        ...
