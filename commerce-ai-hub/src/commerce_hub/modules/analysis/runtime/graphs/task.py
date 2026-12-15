from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from commerce_hub.foundation.clock import canonical
from commerce_hub.infrastructure.artifacts import ArtifactRef
import json


class PhaseState(TypedDict, total=False):
    output_ref: str
    output_hash: str


async def run_task_graph(executor, lease):
    """Graph owns dispatch and phase commit. Domain/model work has durable checkpoints/ledger."""
    domain = lease.task_type == "DOMAIN"

    async def run(state):
        handler = executor.domain_handler if domain else executor.review_handler
        if handler is None:
            from commerce_hub.foundation.errors import HubError

            raise HubError("PHASE_HANDLER_NOT_CONFIGURED", 409)
        result = await handler(lease)
        artifact = executor.store.put_immutable(canonical(result).encode())
        return {"output_ref": artifact.path, "output_hash": artifact.content_hash}

    def commit(state):
        value = json.loads(executor.store.read(ArtifactRef(state["output_ref"], state["output_hash"])))
        if domain:
            executor.commit_domain(lease, value)
        else:
            executor.commit_review(lease, value)
        return {}

    graph = StateGraph(PhaseState)
    graph.add_node("domain_subgraph" if domain else "review_subgraph", run)
    graph.add_node("publish_phase_projection", commit)
    graph.add_edge(START, "domain_subgraph" if domain else "review_subgraph")
    graph.add_edge("domain_subgraph" if domain else "review_subgraph", "publish_phase_projection")
    graph.add_edge("publish_phase_projection", END)
    await graph.compile().ainvoke({}, {"recursion_limit": 8})
