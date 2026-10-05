import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    root: Path
    opencode_url: str = "http://127.0.0.1:4096"

    @classmethod
    def load(cls):
        return cls(
            Path(os.environ.get("GRA_ROOT", ".")).resolve(),
            os.environ.get("GRA_OPENCODE_URL", "http://127.0.0.1:4096"),
        )

    @property
    def runs(self):
        return self.root / ".cache/gnu-radio-agent/runs"

    @property
    def database(self):
        return self.root / ".cache/gnu-radio-web/metadata.sqlite3"

    @property
    def index(self):
        return self.root / ".cache/gnu-radio-blocks/index.json"

    @property
    def environment(self):
        return self.root / ".cache/gnu-radio-environment/snapshot.json"
