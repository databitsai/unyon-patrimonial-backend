from app.core.interfaces.repositories.case_repository import AbstractCaseRepository
from app.core.interfaces.services.agent_service import AbstractAgentService


class InvestigateCaseUseCase:
    """Orchestrates the AI-driven investigation of a case."""

    def __init__(
        self,
        case_repository: AbstractCaseRepository,
        agent_service: AbstractAgentService,
    ) -> None:
        self._case_repository = case_repository
        self._agent_service = agent_service

    async def execute(self, case_id: str) -> None:
        # TODO: implement investigation workflow
        pass
