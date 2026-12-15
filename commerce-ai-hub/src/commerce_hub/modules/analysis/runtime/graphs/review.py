import json
from langgraph.graph import StateGraph, START, END
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AuditEvent
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.modules.analysis.runtime.checkpointer import MySQLSaver, graph_thread
from commerce_hub.modules.analysis.runtime.graphs.domain import DomainState


async def run_review_graph(c, lease):
    config = {"configurable": {"thread_id": graph_thread(lease.binding)}, "recursion_limit": 8}
    saver = MySQLSaver(c.db, c.settings, lease)

    def record(code, ordinal):
        with saver.runtime.locked(lease) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            s = locked[0]
            key = digest([lease.binding["taskId"], code])[:26]
            if not s.get(AuditEvent, key):
                s.add(
                    AuditEvent(
                        id=key,
                        actor_id=lease.binding["scope"]["actorId"],
                        analysis_id=lease.binding["analysisId"],
                        event_type="GRAPH_NODE_COMPLETED",
                        reason_code=code,
                        details_json={"taskId": lease.binding["taskId"], "ordinal": ordinal, "code": code},
                    )
                )

    async def candidate(state):
        value = await c.reports.prepare_review(lease)
        artifact = c.store.put_immutable(canonical(value).encode())
        record("freeze_review_candidate", 0)
        return {"prepared_ref": artifact.path, "prepared_hash": artifact.content_hash}

    async def review(state):
        prepared = json.loads(c.store.read(ArtifactRef(state["prepared_ref"], state["prepared_hash"])))
        manifest = c.snapshots.read(lease.binding["snapshotRef"], lease.binding["scope"])
        await c.origin.manifest(manifest)
        value = await c.reports.generate_review(lease, prepared)
        artifact = c.store.put_immutable(canonical(value).encode())
        record("independent_cloud_review", 1)
        return {"result_ref": artifact.path, "result_hash": artifact.content_hash}

    builder = StateGraph(DomainState)
    builder.add_node("freeze_review_candidate", candidate)
    builder.add_node("independent_cloud_review", review)
    builder.add_edge(START, "freeze_review_candidate")
    builder.add_edge("freeze_review_candidate", "independent_cloud_review")
    builder.add_edge("independent_cloud_review", END)
    graph = builder.compile(checkpointer=saver)
    previous = await graph.aget_state(config)
    value = await graph.ainvoke(None if previous.values else {}, config, durability="sync")
    return json.loads(c.store.read(ArtifactRef(value["result_ref"], value["result_hash"])))
