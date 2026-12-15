"""离线样本源：读 JSON，算出可复现的 manifest hash。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from commerce_hub.modules.domain.replenishment_snapshot import _to_snapshot, _parse_dt

from commerce_hub.contracts.common import SnapshotMode
from commerce_hub.foundation.replenishment_errors import AppError
from commerce_hub.modules.domain.replenishment_ports import SkuSnapshot, SnapshotRef


def _find_default_fixture() -> Path:
    from commerce_hub.foundation.paths import ROOT

    return ROOT / "fixtures/replenishment/skus.json"


DEFAULT_FIXTURE = _find_default_fixture()


def canonical_hash(payload: Any) -> str:
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class FixtureSource:
    """本地样本实现。同一份文件两次 bind 必须得到同一个 snapshotId。"""

    mode = SnapshotMode.FIXTURE

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._payload: dict[str, Any] = {}
        self._by_sku: dict[str, dict[str, Any]] = {}
        self._ref: SnapshotRef | None = None

    @classmethod
    def default(cls) -> FixtureSource:
        return cls(DEFAULT_FIXTURE)

    def bind(self) -> SnapshotRef:
        raw = json.loads(self._path.read_text("utf-8"))
        self._payload = raw
        self._by_sku = {item["sku"]: item for item in raw.get("skus", [])}
        manifest = canonical_hash(raw)
        self._ref = SnapshotRef(
            snapshot_id=manifest[:26],
            manifest_hash=manifest,
            as_of=_parse_dt(raw.get("asOf")),
            mode=self.mode,
            source=str(self._path),
        )
        return self._ref

    @property
    def ref(self) -> SnapshotRef:
        if self._ref is None:
            self.bind()
        assert self._ref is not None
        return self._ref

    def list_skus(self) -> list[str]:
        if not self._by_sku:
            self.bind()
        return list(self._by_sku)

    def load(self, sku: str) -> SkuSnapshot:
        if not self._by_sku:
            self.bind()
        item = self._by_sku.get(sku)
        if item is None:
            raise AppError("SNAPSHOT_NOT_FOUND", f"快照中没有 SKU {sku}", 404)
        return _to_snapshot(item)
