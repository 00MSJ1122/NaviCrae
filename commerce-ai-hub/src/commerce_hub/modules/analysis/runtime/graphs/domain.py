import json
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import AuditEvent
from commerce_hub.modules.analysis.runtime.checkpointer import MySQLSaver, graph_thread
from commerce_hub.modules.domain.explainer import explain_prepared


class DomainState(TypedDict, total=False):
    prepared_ref: str
    prepared_hash: str
    result_ref: str
    result_hash: str
    finished: bool
    ready: bool


async def run_domain_graph(container, lease, ctx, services, handler):
    saver = MySQLSaver(container.db, container.settings, lease)
    config = {"configurable": {"thread_id": graph_thread(lease.binding)}, "recursion_limit": 20}

    performance = ctx.manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}
    from commerce_hub.modules.domain.prepared import initial, validate_stage
    from commerce_hub.contracts.performance import execution_mode
    deterministic = performance and execution_mode(ctx.manifest["request"]) == "DETERMINISTIC"

    def read(state):
        if not state.get("prepared_ref"):
            return initial(ctx) if performance else {}
        return json.loads(container.store.read(ArtifactRef(state["prepared_ref"], state["prepared_hash"])))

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
                        actor_id=ctx.manifest["scope"]["actorId"],
                        analysis_id=lease.binding["analysisId"],
                        event_type="GRAPH_NODE_COMPLETED",
                        reason_code=code,
                        details_json={"taskId": lease.binding["taskId"], "ordinal": ordinal, "code": code},
                    )
                )

    async def authorize(state):
        await container.origin.manifest(ctx.manifest)
        return {}

    def stage(name, ordinal):
        async def invoke(state):
            previous = read(state)
            value = await getattr(handler, name)(ctx, ctx.manifest["request"], services, previous)
            if performance:
                validate_stage(ctx, handler, previous, value, name)
            artifact = container.store.put_immutable(canonical(value).encode())
            record(name, ordinal)
            result = value.get("result")
            return {
                "prepared_ref": artifact.path,
                "prepared_hash": artifact.content_hash,
                "finished": result is not None,
                "ready": bool(result and result["dataStatus"] == "READY"),
            }

        return invoke

    async def explain(state):
        value = await explain_prepared(ctx, ctx.manifest["request"], services, read(state)["result"])
        artifact = container.store.put_immutable(canonical(value).encode())
        record("cloud_explanation", len(handler.stages))
        return {"result_ref": artifact.path, "result_hash": artifact.content_hash}

    async def blocked(state):
        artifact = container.store.put_immutable(canonical(read(state)["result"]).encode())
        return {"result_ref": artifact.path, "result_hash": artifact.content_hash}

    builder = StateGraph(DomainState)
    builder.add_node("authorize", authorize)
    builder.add_edge(START, "authorize")
    previous = "authorize"
    for ordinal, name in enumerate(handler.stages):
        builder.add_node(name, stage(name, ordinal))
        if previous == "authorize":
            builder.add_edge(previous, name)
        else:
            builder.add_conditional_edges(
                previous,
                lambda state, nxt=name: (
                    ("cloud_explanation" if state["ready"] and not deterministic else "blocked") if state["finished"] else nxt
                ),
            )
        previous = name
    builder.add_conditional_edges(
        previous, lambda state: "cloud_explanation" if state["ready"] and not deterministic else "blocked"
    )
    builder.add_node("cloud_explanation", explain)
    builder.add_node("blocked", blocked)
    builder.add_edge("cloud_explanation", END)
    builder.add_edge("blocked", END)
    graph = builder.compile(checkpointer=saver)
    previous_state = await graph.aget_state(config)
    value = await graph.ainvoke(None if previous_state.values else {}, config, durability="sync")
    return json.loads(container.store.read(ArtifactRef(value["result_ref"], value["result_hash"])))
