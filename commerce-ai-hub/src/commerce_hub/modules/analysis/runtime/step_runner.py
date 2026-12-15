from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.modules.analysis.runtime.runtime_store import RuntimeStore
from commerce_hub.modules.analysis.runtime.task_executor import TaskLease
import json


class PersistentStepRunner:
    def __init__(self, db, store, settings):
        self.runtime, self.store = RuntimeStore(db, settings), store

    def run(self, binding, key, input_value, fn):
        lease = TaskLease(binding, binding["agentId"], "DOMAIN")
        fingerprint = digest(
            {
                "input": input_value,
                "snapshot": binding["snapshotRef"],
                "scopeHash": binding["scope"]["scopeHash"],
            }
        )

        def change(rt, a, t):
            old = rt["sharedSteps"].get(key)
            if old:
                if old["inputFingerprint"] != fingerprint:
                    raise HubError("STEP_FINGERPRINT_MISMATCH", 409)
                if old["phase"] == "READY":
                    return json.loads(self.store.read(ArtifactRef(old["artifactRef"], old["artifactHash"])))
            result = fn()
            artifact = self.store.put_immutable(canonical(result).encode())
            rt["sharedSteps"][key] = {
                "stepCode": key,
                "inputFingerprint": fingerprint,
                "phase": "READY",
                "ownerTaskId": t.id,
                "ownerToken": binding["leaseToken"],
                "leaseUntil": binding["deadlineAt"],
                "dependencyVersions": [binding["snapshotRef"]["manifestHash"]],
                "artifactRef": artifact.path,
                "artifactHash": artifact.content_hash,
            }
            return result

        return self.runtime.mutate(lease, change)
