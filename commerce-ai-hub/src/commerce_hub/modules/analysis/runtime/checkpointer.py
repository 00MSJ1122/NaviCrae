import base64
from sqlalchemy import select
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, WRITES_IDX_MAP
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import GraphCheckpoint, GraphWrite
from commerce_hub.modules.analysis.runtime.runtime_store import RuntimeStore


def graph_thread(binding):
    return digest(
        {k: binding[k] for k in ("analysisId", "taskId", "scope", "capabilityReleaseId", "snapshotRef")}
    )


class MySQLSaver(BaseCheckpointSaver):
    """Private, lease-fenced saver. No public thread-id lookup or deserialization endpoint."""

    def __init__(self, db, settings, lease):
        super().__init__()
        self.db, self.lease = db, lease
        self.runtime = RuntimeStore(db, settings)
        self.thread = graph_thread(lease.binding)

    def _guard(self, config):
        if config.get("configurable", {}).get("thread_id") != self.thread:
            raise HubError("GRAPH_SCOPE_DENIED", 403)
        locked = self.runtime.locked(self.lease)
        return locked

    def _pack(self, value):
        kind, body = self.serde.dumps_typed(value)
        return {"type": kind, "data": base64.b64encode(body).decode("ascii")}

    def _unpack(self, value):
        return self.serde.loads_typed((value["type"], base64.b64decode(value["data"])))

    def _key(self, thread, ns, cp):
        return digest([thread, ns, cp])

    def get_tuple(self, config):
        with self._guard(config) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            s = locked[0]
            c = config["configurable"]
            ns = c.get("checkpoint_ns", "")
            q = select(GraphCheckpoint).where(
                GraphCheckpoint.thread_id == self.thread, GraphCheckpoint.namespace == ns
            )
            if c.get("checkpoint_id"):
                q = q.where(GraphCheckpoint.checkpoint_id == c["checkpoint_id"])
            row = s.scalar(q.order_by(GraphCheckpoint.checkpoint_id.desc()).limit(1))
            if not row:
                return None
            writes = list(
                s.scalars(
                    select(GraphWrite)
                    .where(GraphWrite.checkpoint_key == row.id)
                    .order_by(GraphWrite.task_path, GraphWrite.task_id, GraphWrite.ordinal)
                )
            )
            cfg = {
                "configurable": {
                    "thread_id": self.thread,
                    "checkpoint_ns": ns,
                    "checkpoint_id": row.checkpoint_id,
                }
            }
            parent = (
                {
                    "configurable": {
                        "thread_id": self.thread,
                        "checkpoint_ns": ns,
                        "checkpoint_id": row.parent_id,
                    }
                }
                if row.parent_id
                else None
            )
            return CheckpointTuple(
                cfg,
                self._unpack(row.payload),
                row.metadata_json,
                parent,
                [(w.task_id, w.channel, self._unpack(w.payload)) for w in writes],
            )

    def put(self, config, checkpoint, metadata, new_versions):
        with self._guard(config) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            s = locked[0]
            c = config["configurable"]
            ns = c.get("checkpoint_ns", "")
            key = self._key(self.thread, ns, checkpoint["id"])
            if not s.get(GraphCheckpoint, key):
                s.add(
                    GraphCheckpoint(
                        id=key,
                        analysis_id=self.lease.binding["analysisId"],
                        thread_id=self.thread,
                        namespace=ns,
                        checkpoint_id=checkpoint["id"],
                        parent_id=c.get("checkpoint_id"),
                        payload=self._pack(checkpoint),
                        metadata_json=metadata,
                    )
                )
        return {
            "configurable": {"thread_id": self.thread, "checkpoint_ns": ns, "checkpoint_id": checkpoint["id"]}
        }

    def put_writes(self, config, writes, task_id, task_path=""):
        with self._guard(config) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            s = locked[0]
            c = config["configurable"]
            cp = self._key(self.thread, c.get("checkpoint_ns", ""), c["checkpoint_id"])
            for index, (channel, value) in enumerate(writes):
                ordinal = WRITES_IDX_MAP.get(channel, index)
                key = digest([cp, task_id, ordinal])
                old = s.get(GraphWrite, key)
                if old and ordinal >= 0:
                    continue
                if old:
                    old.payload = self._pack(value)
                    old.channel = channel
                else:
                    s.add(
                        GraphWrite(
                            id=key,
                            checkpoint_key=cp,
                            task_id=task_id,
                            task_path=task_path,
                            ordinal=ordinal,
                            channel=channel,
                            payload=self._pack(value),
                        )
                    )

    def list(self, config, *, filter=None, before=None, limit=None):
        # Diagnostic listing is scoped to the exact same authorized lease.
        with self._guard(config) as locked:
            if locked is None:
                raise HubError("STALE_LEASE", 409)
            q = select(GraphCheckpoint).where(
                GraphCheckpoint.thread_id == self.thread,
                GraphCheckpoint.namespace == config["configurable"].get("checkpoint_ns", ""),
            )
            if before:
                q = q.where(GraphCheckpoint.checkpoint_id < before["configurable"]["checkpoint_id"])
            rows = list(
                locked[0].scalars(q.order_by(GraphCheckpoint.checkpoint_id.desc()).limit(limit or 100))
            )
            ids = [
                r.checkpoint_id
                for r in rows
                if not filter or all(r.metadata_json.get(k) == v for k, v in filter.items())
            ]
        for cp in ids:
            yield self.get_tuple({"configurable": {**config["configurable"], "checkpoint_id": cp}})

    async def aget_tuple(self, config):
        return self.get_tuple(config)

    async def aput(self, config, checkpoint, metadata, new_versions):
        return self.put(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        self.put_writes(config, writes, task_id, task_path)

    async def alist(self, config, *, filter=None, before=None, limit=None):
        for row in self.list(config, filter=filter, before=before, limit=limit):
            yield row
