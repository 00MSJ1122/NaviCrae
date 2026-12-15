from sqlalchemy import select
from commerce_hub.foundation.clock import canonical, digest, new_id, parse_time
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import hash_password, verify_password
from commerce_hub.infrastructure.mysql import Actor, FactRecord, KnowledgeDocument, AuditEvent


class SeedImporter:
    def __init__(self, db, store, settings):
        self.db, self.store, self.settings = db, store, settings

    def run(self, seed):
        cfg = self.settings
        if (
            cfg.profile != "cx_mvp"
            or not cfg.demo_mode
            or cfg.environment != "sandbox"
            or cfg.demo_database_name != "commerce_hub_agents"
            or self.db.engine.url.database != cfg.demo_database_name
        ):
            raise HubError("SEED_TARGET_DENIED", 403)
        if (
            seed.get("environment") != "sandbox"
            or len(seed["documents"]) > 40
            or sum(len(d["chunks"]) for d in seed["documents"]) > 200
        ):
            raise HubError("SEED_INVALID")
        for d in seed["documents"]:
            meta = {
                k: v for k, v in d.items() if k not in ("chunks", "contentHash", "metadataHash", "revoked")
            }
            if (
                digest(d["chunks"]) != d["contentHash"]
                or digest(meta) != d["metadataHash"]
                or any(digest(c["text"].encode()) != c["contentHash"] for c in d["chunks"])
            ):
                raise HubError("SOURCE_HASH_MISMATCH")
        for f in seed["facts"]:
            if digest({k: v for k, v in f.items() if k != "contentHash"}) != f["contentHash"]:
                raise HubError("SOURCE_HASH_MISMATCH")
        with self.db.uow() as s:
            for a in seed["actors"]:
                if not s.get(Actor, a["actorId"]):
                    password = {
                        "DEMO_PASSWORD_A": cfg.demo_password_a,
                        "DEMO_PASSWORD_B": cfg.demo_password_b,
                        "DEMO_PASSWORD_APPROVER": cfg.demo_password_approver,
                    }[a["passwordFromEnvironment"]]
                    if not password.get_secret_value():
                        raise HubError("DEMO_PASSWORD_NOT_CONFIGURED", 409)
                    s.add(
                        Actor(
                            id=a["actorId"],
                            username=cfg.demo_username_a if a["actorId"] == "DEMO_A" else a["username"],
                            password_hash=hash_password(
                                password.get_secret_value(),
                                minimum_length=5 if a["actorId"] == "DEMO_A" else 8,
                            ),
                            tenant_id=a["tenantId"],
                            environment=a["environment"],
                            store_ids=a["storeIds"],
                            auth_epoch=a["scopeEpoch"],
                            enabled=True,
                            roles=a.get("roles", ["ANALYST", "EXECUTOR"]),
                        )
                    )
            # The configured platform account owns every workspace action role.
            primary = s.get(Actor, "DEMO_A")
            if (primary and primary.username == cfg.demo_username_a == "admin"
                    and "ADMIN" not in primary.roles):
                primary.roles = [*primary.roles, "ADMIN"]
                s.add(AuditEvent(id=new_id(), actor_id=primary.id,
                    event_type="WORKSPACE_ADMIN_GRANTED", reason_code="CONFIGURED_PLATFORM_ADMIN",
                    details_json={"tenantId": primary.tenant_id, "environment": primary.environment}))
            approver = s.get(Actor, "DEMO_APPROVER")
            if (
                approver
                and cfg.demo_password_approver.get_secret_value()
                and not verify_password(cfg.demo_password_approver.get_secret_value(), approver.password_hash)
            ):
                approver.password_hash = hash_password(cfg.demo_password_approver.get_secret_value())
                approver.auth_epoch += 1
            for d in seed["documents"]:
                old = s.scalar(
                    select(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.tenant_id == d["tenantId"],
                        KnowledgeDocument.environment == d["environment"],
                        KnowledgeDocument.document_id == d["documentId"],
                        KnowledgeDocument.version == d["version"],
                    )
                    .with_for_update()
                )
                if old:
                    if (old.content_hash, old.metadata_hash) != (d["contentHash"], d["metadataHash"]):
                        raise HubError("VERSION_IMMUTABLE", 409)
                    continue
                artifact = self.store.put_immutable(canonical(d["chunks"]).encode())
                meta = {
                    k: v
                    for k, v in d.items()
                    if k not in ("chunks", "contentHash", "metadataHash", "revoked")
                }
                s.add(
                    KnowledgeDocument(
                        id=new_id(),
                        tenant_id=d["tenantId"],
                        environment=d["environment"],
                        document_id=d["documentId"],
                        version=d["version"],
                        store_ids=d["storeIds"],
                        kind=d["kind"],
                        policy_family=d["policyFamily"],
                        metadata_json=meta,
                        metadata_hash=d["metadataHash"],
                        content_ref=artifact.path,
                        content_hash=artifact.content_hash,
                        revoked=d["revoked"],
                    )
                )
            for f in seed["facts"]:
                old = s.scalar(
                    select(FactRecord)
                    .where(
                        FactRecord.tenant_id == f["tenantId"],
                        FactRecord.environment == f["environment"],
                        FactRecord.source_system == "SYNTHETIC",
                        FactRecord.source_id == f["sourceId"],
                        FactRecord.source_version == f["version"],
                    )
                    .with_for_update()
                )
                if old:
                    if old.content_hash != f["contentHash"]:
                        raise HubError("VERSION_IMMUTABLE", 409)
                    continue
                payload = {k: v for k, v in f.items() if k != "contentHash"}
                artifact = self.store.put_immutable(canonical(payload).encode())
                s.add(
                    FactRecord(
                        id=new_id(),
                        tenant_id=f["tenantId"],
                        environment=f["environment"],
                        store_id=f["storeId"],
                        source_system="SYNTHETIC",
                        source_id=f["sourceId"],
                        source_version=f["version"],
                        kind="ORDER",
                        payload_ref=artifact.path,
                        content_hash=artifact.content_hash,
                        observed_at=parse_time(f["observedAt"]),
                        revoked=False,
                    )
                )
            s.add(
                AuditEvent(
                    id=new_id(),
                    actor_id="SEED_OPERATOR",
                    event_type="DEMO_SEED",
                    reason_code="SYNTHETIC",
                    details_json={"documents": len(seed["documents"]), "facts": len(seed["facts"])},
                )
            )
        return {"documents": len(seed["documents"]), "facts": len(seed["facts"])}
