from abc import ABC, abstractmethod
from typing import Any, Dict


class BaseNode(ABC):
    """Base class for all LangGraph agent nodes."""

    name: str = "base_node"

    @abstractmethod
    async def __call__(self, state: Dict[str, Any]) -> Dict[str, Any]:
        ...
