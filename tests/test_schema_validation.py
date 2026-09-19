from __future__ import annotations

import unittest

from gnu_radio_agent_stage0.schema_validation import SchemaValidator
from gnu_radio_agent_stage0.contract_validation import ContractValidator
import yaml

from .support import ROOT, catalog, mutable_record


class SchemaValidationTests(unittest.TestCase):
    def test_committed_catalog_matches_public_schemas(self) -> None:
        diagnostics = SchemaValidator(ROOT / "schemas").validate_catalog(catalog())
        self.assertEqual([], diagnostics)

    def test_invalid_capability_id_is_reported_with_path(self) -> None:
        base = catalog()
        document = mutable_record(base, "demod.am.envelope")
        document["metadata"]["id"] = "not valid"
        diagnostics = SchemaValidator(ROOT / "schemas").validate_document("Capability", document)
        self.assertEqual("schema.invalid", diagnostics[0].code)
        self.assertEqual("$/metadata/id", diagnostics[0].path)

    def test_configuration_files_match_public_contracts(self) -> None:
        validator = ContractValidator(ROOT / "schemas")
        for filename, schema in (("version_matrix.yaml", "version-matrix.schema.json"), ("safety_policy.yaml", "safety-policy.schema.json")):
            document = yaml.safe_load((ROOT / "config" / filename).read_text(encoding="utf-8"))
            self.assertEqual([], validator.validate(schema, document, filename))

    def test_scope_request_examples_match_public_contract(self) -> None:
        validator = ContractValidator(ROOT / "schemas")
        for source in sorted((ROOT / "examples").glob("scope-request-*.yaml")):
            document = yaml.safe_load(source.read_text(encoding="utf-8"))
            self.assertEqual([], validator.validate("scope-request.schema.json", document, str(source)))


if __name__ == "__main__":
    unittest.main()
