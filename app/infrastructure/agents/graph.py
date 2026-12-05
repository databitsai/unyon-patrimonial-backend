from typing import Any, Dict, List, TypedDict

from langgraph.graph import END, StateGraph


class InvestigationState(TypedDict):
    case_id: str
    messages: List[Any]
    analysis: Dict[str, Any]


def build_investigation_graph() -> StateGraph:
    """Returns the compiled LangGraph investigation workflow. Nodes to be wired here."""
    graph = StateGraph(InvestigationState)
    # TODO: add nodes and edges
    return graph
