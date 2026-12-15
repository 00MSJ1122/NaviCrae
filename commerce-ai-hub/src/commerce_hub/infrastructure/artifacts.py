import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from commerce_hub.foundation.clock import digest


@dataclass(frozen=True)
class ArtifactRef:
    path: str
    content_hash: str


class ArtifactStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, relative):
        p = Path(relative)
        target = (self.root / p).resolve()
        def comparable(path):
            value = str(path)
            # Windows resolve may return the extended namespace during concurrent creation.
            # Compare equivalent canonical spellings, while retaining the resolved I/O target.
            if os.name == 'nt':
                if value.startswith('\\\\?\\UNC\\'):
                    value = '\\\\' + value[8:]
                elif value.startswith('\\\\?\\'):
                    value = value[4:]
            return Path(value)
        if p.is_absolute() or not comparable(target).is_relative_to(comparable(self.root)) or ".." in p.parts:
            raise ValueError("ARTIFACT_PATH_DENIED")
        return target

    def put_immutable(self, data: bytes) -> ArtifactRef:
        h = digest(data)
        return self.put_named("objects/" + h[:2] + "/" + h, data)

    def put_named(self, relative: str, data: bytes) -> ArtifactRef:
        p = self._path(relative)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            if p.read_bytes() != data:
                raise ValueError("ARTIFACT_IMMUTABLE")
            return ArtifactRef(relative, digest(data))
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".pending-")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            try:
                os.link(tmp, p)  # publish iff absent; no concurrent overwrite
            except FileExistsError:
                if p.read_bytes() != data:
                    raise ValueError("ARTIFACT_IMMUTABLE")
        finally:
            Path(tmp).unlink(missing_ok=True)
        return ArtifactRef(relative, digest(data))

    def read(self, ref: ArtifactRef) -> bytes:
        body = self._path(ref.path).read_bytes()
        if digest(body) != ref.content_hash:
            raise ValueError("ARTIFACT_HASH_MISMATCH")
        return body

    def read_named(self, path: str) -> bytes:
        return self._path(path).read_bytes()

    def collect_orphans(self, referenced: set[str], minimum_age=3600, delete=False):
        import time

        cutoff = time.time() - max(3600, minimum_age)
        candidates = []
        for p in sorted((self.root / "objects").glob("*/*")):
            relative = p.relative_to(self.root).as_posix()
            self._path(relative)
            if p.is_file() and relative not in referenced and p.stat().st_mtime < cutoff:
                candidates.append(relative)
                if delete:
                    p.unlink()
        return candidates
