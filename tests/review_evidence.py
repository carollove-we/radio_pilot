import copy
import json

from gnu_radio_review.reader import load_reader


def read_all(reader, session="test-independent-reviewer", agent="dsp-reviewer"):
    response = reader.read(session, agent, reread=True)
    content = copy.deepcopy(response["content"])
    objects = {}
    for ref in response["required_artifacts"]:
        parts = []
        cursor = None
        while True:
            response = reader.read(
                session, agent, response["context_id"], cursor, ref["artifact_id"],
                reread=not parts and cursor is None,
            )
            if response.get("encoding") == "json-text":
                parts.append(response["content"])
            else:
                objects[ref["artifact_id"]] = response["content"]
            if response["artifact_complete"]:
                if parts:
                    objects[ref["artifact_id"]] = json.loads("".join(parts))
                break
            cursor = response["next_cursor"]

    def expand(value):
        if isinstance(value, dict):
            if "$artifact" in value:
                return expand(objects[value["$artifact"]])
            return {k: expand(v) for k, v in value.items()}
        return [expand(v) for v in value] if isinstance(value, list) else value

    return {
        "reviewer_session": session,
        "evidence_receipt": response.get("evidence_receipt"),
    }, json.dumps(expand(content))


def evidence_args(workflow, scope):
    reader = load_reader(
        workflow.state_dir, scope, workflow.block_index, workflow.environment
    )
    return read_all(reader)[0]


def cli_evidence_args(state, index, environment):
    reader = load_reader(state, "original", index, environment)
    args, _ = read_all(reader)
    return [
        "--reviewer-session",
        args["reviewer_session"],
        "--evidence-receipt",
        args["evidence_receipt"],
    ]
