"""External teaching references. They are NOT approved business policy evidence."""

import asyncio
import re
import httpx
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.tls import teaching_host_context

BASE = "https://47.107.76.124/data-lab"
DENIED = re.compile(r"expected|worked_example|gold|answer.key|caseId|评分表|教师答案|算例|现场管理", re.I)


class DataLabKnowledge:
    def __init__(self, settings, transport=None):
        self.settings, self.transport = settings, transport

    @property
    def status(self):
        return (
            "REFERENCE_CONFIGURED"
            if self.settings.knowledge_api_key.get_secret_value() and self.settings.knowledge_ca_file
            else "NOT_CONFIGURED"
        )

    async def _request(self, path, body=None):
        s = self.settings
        if self.status == "NOT_CONFIGURED":
            raise HubError("KNOWLEDGE_NOT_CONFIGURED", 409)
        if s.knowledge_base_url.rstrip("/") != BASE or path not in {"/knowledge/search", "/knowledge/status"}:
            raise HubError("KNOWLEDGE_ENDPOINT_DENIED", 409)
        tls = teaching_host_context(s.knowledge_ca_file, "KNOWLEDGE_TLS_TRUST_NOT_CONFIRMED")
        try:
            async with asyncio.timeout(5):
                async with httpx.AsyncClient(
                    verify=tls, transport=self.transport, trust_env=False, follow_redirects=False, timeout=5
                ) as c:
                    async with c.stream(
                        "POST" if body is not None else "GET",
                        BASE + path,
                        json=body,
                        headers={"X-API-Key": s.knowledge_api_key.get_secret_value()},
                    ) as r:
                        if r.status_code == 429:
                            raise HubError("KNOWLEDGE_RATE_LIMIT", 429)
                        if r.status_code in {401, 403}:
                            raise HubError("KNOWLEDGE_ACCESS_DENIED", 403)
                        if r.status_code != 200:
                            raise HubError("KNOWLEDGE_UPSTREAM_ERROR", 409)
                        parts = []
                        size = 0
                        async for chunk in r.aiter_bytes():
                            size += len(chunk)
                            if size > 1024 * 1024:
                                raise HubError("KNOWLEDGE_RESPONSE_LIMIT", 409)
                            parts.append(chunk)
                        import json

                        return json.loads(b"".join(parts))
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise HubError("KNOWLEDGE_UNAVAILABLE", 409) from None

    async def probe(self):
        d = await self._request("/knowledge/status")
        if not isinstance(d, dict):
            raise HubError("KNOWLEDGE_ENVELOPE_INVALID", 409)
        return {
            k: d[k]
            for k in ("collection", "model", "dimension", "chunks", "sources", "manifest_sha256")
            if k in d
        }

    async def search(self, query, limit=5):
        if (
            not isinstance(query, str)
            or not 2 <= len(query.strip()) <= 500
            or type(limit) is not int
            or not 1 <= limit <= 8
        ):
            raise HubError("INVALID_KNOWLEDGE_QUERY")
        data = await self._request("/knowledge/search", {"query": query.strip(), "limit": limit})
        if not isinstance(data, dict) or not isinstance(data.get("hits"), list) or len(data["hits"]) > limit:
            raise HubError("KNOWLEDGE_ENVELOPE_INVALID", 409)
        hits = []
        for h in data["hits"]:
            if not isinstance(h, dict):
                raise HubError("KNOWLEDGE_ENVELOPE_INVALID", 409)
            required = ("id", "text", "sha256", "version", "source", "section", "title", "role")
            if any(not isinstance(h.get(k), str) or len(h[k]) > 64000 for k in required):
                raise HubError("KNOWLEDGE_ENVELOPE_INVALID", 409)
            if (
                h["role"] != "student"
                or not h["source"].startswith("curriculum/")
                or DENIED.search(h["text"] + h["section"] + h["source"] + h["title"])
            ):
                continue
            if not re.fullmatch("[a-f0-9]{64}", h["sha256"]) or type(h.get("chunk_index")) is not int:
                raise HubError("KNOWLEDGE_ENVELOPE_INVALID", 409)
            content_hash = digest(h["text"].encode())
            locator = h["section"] + "#chunk=" + str(h["chunk_index"])
            hits.append(
                {
                    "id": h["id"],
                    "title": h["title"],
                    "section": h["section"],
                    "text": h["text"],
                    "version": h["version"],
                    "source": h["source"],
                    "sourceSha256": h["sha256"],
                    "contentHash": content_hash,
                    "score": h.get("score"),
                    "approvedForBusinessDecision": False,
                    "sourceRef": {
                        "kind": "KNOWLEDGE",
                        "sourceSystem": "DATA_LAB_REFERENCE",
                        "sourceId": h["source"],
                        "sourceVersion": h["version"],
                        "contentHash": content_hash,
                        "locator": locator,
                    },
                }
            )
        return {
            "mode": "REFERENCE_ONLY",
            "approvedForBusinessDecision": False,
            "hits": hits,
            "filteredCount": len(data["hits"]) - len(hits),
            "notice": "教学参考资料，未作为退货或合规政策批准。相似度不等于正确率。",
        }
