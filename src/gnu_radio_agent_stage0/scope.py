from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .catalog import Catalog
from .composition import CompositionValidator


STATUSES = {"supported", "unsupported", "need_more_information"}


@dataclass(frozen=True)
class ScopeJudge:
    """Deterministic final authority over an untrusted semantic proposal."""

    catalog: Catalog
    version_matrix: dict[str, Any]
    safety_policy: dict[str, Any]

    def decide(self, request: dict[str, Any], approved_operations: frozenset[str] = frozenset()) -> dict[str, Any]:
        candidates = sorted(
            request.get("scenario_candidates", []),
            key=lambda item: (-item.get("confidence", 0), item.get("scenario", "")),
        )
        if not candidates:
            if request.get("composition"):
                return self._decide_composition(request, approved_operations)
            return self._unsupported("no_catalog_candidate", "没有可验证的目录候选。")
        scenario_id = candidates[0].get("scenario")
        scenario = self.catalog.get(scenario_id)
        if scenario is None or scenario.kind != "Scenario":
            return self._unsupported("not_whitelisted", f"场景 {scenario_id!r} 不在白名单中。")

        spec = scenario.document["spec"]
        operation = spec["operation"]
        if operation in self.safety_policy["denied_operations"]:
            return self._unsupported("safety_policy", f"安全策略禁止操作 {operation!r}。")
        if operation in self.safety_policy["approval_required_operations"] and operation not in approved_operations:
            return self._unsupported("approval_required", "该操作需要显式审批。")

        parameters = request.get("parameters", {})
        required = sorted(spec.get("required_parameters", []))
        missing = [name for name in required if name not in parameters]
        if missing:
            prompts = spec.get("questions", {})
            return {
                "status": "need_more_information",
                "scenario_candidates": candidates,
                "missing_parameters": missing,
                "questions": [prompts.get(name, f"请提供参数 {name}。") for name in missing],
                "requires_hardware": spec.get("requires_hardware", False),
            }
        parameter_error = self._validate_parameters(parameters, spec.get("parameters", {}))
        if parameter_error:
            return self._unsupported("invalid_parameter", parameter_error)

        environment = request.get("environment", {})
        missing_modules = sorted(set(spec.get("required_modules", [])) - set(environment.get("modules", [])))
        if missing_modules:
            return self._unsupported("missing_dependency", f"环境缺少模块：{', '.join(missing_modules)}。", missing_modules=missing_modules)
        supported_versions = self.version_matrix["supported"]["gnuradio"]
        if environment.get("gnuradio_version") not in supported_versions:
            return self._unsupported("unsupported_version", "GNU Radio 版本不在首版兼容矩阵中。")
        if environment.get("python_version") not in self.version_matrix["supported"]["python"]:
            return self._unsupported("unsupported_python_version", "Python 版本不在首版兼容矩阵中。")
        if spec.get("requires_hardware") and not self._hardware_available(spec, environment):
            return self._unsupported("missing_hardware", "环境中没有场景要求的硬件。", alternatives=spec.get("alternatives", []))

        return {
            "status": "supported",
            "matched_scenario": scenario_id,
            "required_fragments": sorted(item["ref"] for item in spec.get("fragments", [])),
            "required_capabilities": self._scenario_capabilities(scenario.document),
            "missing_parameters": [],
            "requires_hardware": spec.get("requires_hardware", False),
        }

    def _decide_composition(self, request: dict[str, Any], approved_operations: frozenset[str]) -> dict[str, Any]:
        composition = request["composition"]
        operation = composition.get("operation", "")
        if operation in self.safety_policy["denied_operations"]:
            return self._unsupported("safety_policy", f"安全策略禁止操作 {operation!r}。")
        if operation in self.safety_policy["approval_required_operations"] and operation not in approved_operations:
            return self._unsupported("approval_required", "该操作需要显式审批。")
        if operation not in self.safety_policy["allowed_operations"] and operation not in self.safety_policy["approval_required_operations"]:
            return self._unsupported("unknown_operation", f"未知操作 {operation!r}。")
        pipeline = composition.get("pipeline", [])
        validator = CompositionValidator(self.catalog)
        diagnostics = validator.validate(pipeline)
        if diagnostics:
            return self._unsupported("invalid_composition", diagnostics[0].message, diagnostics=[item.as_dict() for item in diagnostics])
        fragments, capabilities = validator.expand(pipeline)
        labels = {label for capability_id in capabilities for label in self.catalog.get(capability_id).document["metadata"]["labels"]}
        required_label = {"simulation": "simulation", "receive": "receive", "transmit": "transmit", "file_processing": "file"}.get(operation)
        if required_label and required_label not in labels:
            return self._unsupported("operation_not_represented", f"组合中没有体现操作 {operation!r} 的白名单能力。")
        modules = sorted({candidate["module"] for capability_id in capabilities for candidate in self.catalog.get(capability_id).document["spec"]["implementation_candidates"]})
        environment = request.get("environment", {})
        missing_modules = sorted(set(modules) - set(environment.get("modules", [])))
        if missing_modules:
            return self._unsupported("missing_dependency", f"环境缺少模块：{', '.join(missing_modules)}。", missing_modules=missing_modules)
        if environment.get("gnuradio_version") not in self.version_matrix["supported"]["gnuradio"]:
            return self._unsupported("unsupported_version", "GNU Radio 版本不在首版兼容矩阵中。")
        if environment.get("python_version") not in self.version_matrix["supported"]["python"]:
            return self._unsupported("unsupported_python_version", "Python 版本不在首版兼容矩阵中。")
        hardware_drivers = sorted({
            driver
            for capability_id in capabilities
            for driver in self.catalog.get(capability_id).document["spec"].get("hardware_drivers", [])
        })
        if hardware_drivers and not self._drivers_available(hardware_drivers, environment):
            return self._unsupported("missing_hardware", "环境中没有组合要求的硬件。")
        return {
            "status": "supported",
            "matched_scenario": None,
            "required_fragments": fragments,
            "required_capabilities": capabilities,
            "missing_parameters": [],
            "requires_hardware": any("hardware" in self.catalog.get(item).document["metadata"]["labels"] for item in capabilities),
        }

    def _scenario_capabilities(self, document: dict[str, Any]) -> list[str]:
        spec = document["spec"]
        result = {spec["source"]["ref"], spec["sink"]["ref"]}
        result.update(item["ref"] for item in spec.get("capabilities", []))
        for fragment_instance in spec.get("fragments", []):
            fragment = self.catalog.get(fragment_instance["ref"])
            if fragment:
                result.update(node["capability"] for node in fragment.document["spec"]["nodes"])
        return sorted(result)

    @staticmethod
    def _validate_parameters(values: dict[str, Any], definitions: dict[str, Any]) -> str | None:
        for name, wrapped in sorted(values.items()):
            if name not in definitions:
                return f"参数 {name!r} 未在场景契约中声明。"
            if not isinstance(wrapped, dict) or "value" not in wrapped or "unit" not in wrapped:
                return f"参数 {name!r} 必须使用 value/unit 结构。"
            definition = definitions[name]
            value = wrapped["value"]
            expected = definition["type"]
            valid_type = {
                "number": isinstance(value, (int, float)) and not isinstance(value, bool),
                "integer": isinstance(value, int) and not isinstance(value, bool),
                "string": isinstance(value, str),
                "boolean": isinstance(value, bool),
            }[expected]
            if not valid_type:
                return f"参数 {name!r} 类型应为 {expected}。"
            if wrapped["unit"] != definition["unit"]:
                return f"参数 {name!r} 单位应为 {definition['unit']!r}。"
            if "minimum" in definition and value < definition["minimum"]:
                return f"参数 {name!r} 小于最小值 {definition['minimum']}。"
            if "maximum" in definition and value > definition["maximum"]:
                return f"参数 {name!r} 大于最大值 {definition['maximum']}。"
        return None

    @staticmethod
    def _hardware_available(spec: dict[str, Any], environment: dict[str, Any]) -> bool:
        return ScopeJudge._drivers_available(spec.get("hardware_drivers", []), environment)

    @staticmethod
    def _drivers_available(required_drivers: list[str], environment: dict[str, Any]) -> bool:
        required = set(required_drivers)
        available = {device.get("driver") for device in environment.get("devices", [])}
        if not required <= available:
            return False
        if environment.get("source") == "fixture":
            return True
        probes = {probe.get("name"): probe for probe in environment.get("probes", [])}
        for driver in required:
            probe_name = "uhd" if driver == "uhd" else "soapy"
            probe = probes.get(probe_name, {})
            if not probe.get("success") or probe.get("device_count", 0) < 1:
                return False
        return True

    @staticmethod
    def _unsupported(code: str, reason: str, **extra: Any) -> dict[str, Any]:
        alternatives = extra.pop("alternatives", [])
        return {"status": "unsupported", "reason_code": code, "reason": reason, "alternatives": alternatives, **extra}
