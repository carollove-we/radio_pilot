"""Cache display state only. Execution and editing always use their own fresh gates."""

import copy
import hashlib
import json
from pathlib import Path

from gnu_radio_validation import capture_dependencies, dependency_stamps


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class PresentationCache:
    def __init__(self, repository):
        self.repository = repository
        self.memory = {}
        # An application upgrade must not reuse an older verifier's display state.
        self.version = digest(
            dependency_stamps(

                    path
                    for path in Path(__file__).parent.parent.rglob("*")
                    if path.suffix in {".py", ".json"}

            )
        )

    def last(self, task_id):
        record = self.memory.get(task_id)
        if record is None:
            record = self.repository.view(task_id)
            if (
                not isinstance(record, dict)
                or not {"fingerprint", "paths", "dependencies", "snapshot"}
                <= record.keys()
            ):
                record = None
            if record:
                self.memory[task_id] = record
        return record

    def get(self, task_id, state, live, build):
        def signature():
            return digest(
                [self.version, live, dependency_stamps([state, *state.rglob("*.json")])]
            )

        fingerprint = signature()
        record = self.last(task_id)
        if (
            record
            and record.get("fingerprint") == fingerprint
            and record["dependencies"] == digest(dependency_stamps(record["paths"]))
        ):
            return copy.deepcopy(record["snapshot"])
        with capture_dependencies() as dependencies:
            result = build()
        # Files created during a calculation must cause another read next time.
        if signature() == fingerprint:
            record = {
                "fingerprint": fingerprint,
                "paths": list(map(str, dependencies)),
                "dependencies": digest(dependency_stamps(dependencies)),
                "snapshot": result,
            }
            self.memory[task_id] = copy.deepcopy(record)
            self.repository.save_view(task_id, record)
        return result
