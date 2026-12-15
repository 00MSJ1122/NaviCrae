from typing import TypedDict


class SnapshotRef(TypedDict):
    snapshotId: str
    manifestHash: str


class SourceRef(TypedDict):
    kind: str
    sourceSystem: str
    sourceId: str
    sourceVersion: str
    contentHash: str
    locator: str
