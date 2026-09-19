#!/usr/bin/env python3
"""Generate the reviewed phase-0 catalog fixtures.

The source data is kept here so repetitive catalog records remain consistent.
Generated YAML is still the runtime source of truth and is committed for review.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
API = "stage0.gnu-radio-agent/v1"


def port(name: str, dtype: str, semantic: str, rate: str, domain: str = "stream") -> dict:
    return {"name": name, "domain": domain, "dtype": dtype, "semantic": semantic, "rate": rate}


def acceptance(metric: str, op: str, target: float, unit: str = "") -> dict:
    return {"metric": metric, "op": op, "target": target, "unit": unit}


def parameter(kind: str, unit: str, required: bool, **extra: object) -> dict:
    return {"type": kind, "unit": unit, "required": required, **extra}


def capability(
    record_id: str,
    summary: str,
    inputs: list[dict],
    outputs: list[dict],
    parameters: dict,
    operations: list[str],
    block_id: str,
    module: str,
    metric: dict,
    labels: list[str],
    constraints: list[dict] | None = None,
    hardware_drivers: list[str] | None = None,
) -> dict:
    return {
        "api_version": API,
        "kind": "Capability",
        "metadata": {"id": record_id, "version": 1, "labels": labels},
        "spec": {
            "summary": summary,
            "inputs": inputs,
            "outputs": outputs,
            "parameters": parameters,
            "hardware_drivers": hardware_drivers or [],
            "constraints": constraints or [],
            "operations": operations,
            "implementation_candidates": [{"id": block_id, "module": module, "gnuradio": "3.10.9.2"}],
            "acceptance": [metric],
        },
    }


AUDIO_IN = port("in", "float32", "audio", "input_rate")
AUDIO_OUT = port("out", "float32", "audio", "output_rate")
BB_IN = port("in", "complex64", "baseband", "input_rate")
BB_OUT = port("out", "complex64", "baseband", "output_rate")
BITS_IN = port("in", "byte", "bits", "symbol_rate")
BITS_OUT = port("out", "byte", "bits", "symbol_rate")


CAPABILITIES = [
    capability("source.tone.audio", "生成确定性音频单音。", [], [AUDIO_OUT], {"output_rate": parameter("number", "Hz", True, minimum=8000), "tone_frequency": parameter("number", "Hz", True, minimum=1)}, ["generate_sine"], "analog_sig_source_x", "gr-analog", acceptance("frequency_error", "lte", 0.1, "Hz"), ["source", "simulation"]),
    capability("source.file.iq", "从交错复数 IQ 文件读取基带样本。", [], [BB_OUT], {"path": parameter("string", "path", True), "output_rate": parameter("number", "Hz", True, minimum=1)}, ["read_iq_file"], "blocks_file_source", "gr-blocks", acceptance("sample_count", "gt", 0, "samples"), ["source", "file"]),
    capability("source.file.wav", "从 WAV 文件读取单声道音频。", [], [AUDIO_OUT], {"path": parameter("string", "path", True), "output_rate": parameter("number", "Hz", True, minimum=8000)}, ["read_wav"], "blocks_wavfile_source", "gr-blocks", acceptance("sample_count", "gt", 0, "samples"), ["source", "file"]),
    capability("source.sdr.uhd", "通过 UHD 设备接收复数基带样本。", [], [BB_OUT], {"center_frequency": parameter("number", "Hz", True, minimum=100000), "output_rate": parameter("number", "Hz", True, minimum=1000), "gain": parameter("number", "dB", False, default=20)}, ["receive_rf"], "uhd_usrp_source", "gr-uhd", acceptance("overflow_count", "eq", 0, "events"), ["source", "hardware", "receive"], hardware_drivers=["uhd"]),
    capability("source.bits.random", "生成可复现的伪随机比特。", [], [BITS_OUT], {"symbol_rate": parameter("number", "symbols/s", True, minimum=1), "seed": parameter("integer", "", False, default=0)}, ["generate_bits"], "blocks_vector_source_x", "gr-blocks", acceptance("bit_balance_error", "lte", 0.1, "ratio"), ["source", "simulation"]),
    capability("sink.audio", "将单声道浮点音频输出到音频设备。", [AUDIO_IN], [], {"input_rate": parameter("number", "Hz", True, minimum=8000)}, ["play_audio"], "audio_sink", "gr-audio", acceptance("underrun_count", "eq", 0, "events"), ["sink", "audio"]),
    capability("sink.file.wav", "将浮点音频写入 WAV 文件。", [AUDIO_IN], [], {"path": parameter("string", "path", True), "input_rate": parameter("number", "Hz", True, minimum=8000)}, ["write_wav"], "blocks_wavfile_sink", "gr-blocks", acceptance("file_samples", "gt", 0, "samples"), ["sink", "file"]),
    capability("sink.null.complex", "消费复数样本而不产生外部副作用。", [BB_IN], [], {"input_rate": parameter("number", "Hz", True, minimum=1)}, ["discard_samples"], "blocks_null_sink", "gr-blocks", acceptance("consumed_samples", "gt", 0, "samples"), ["sink", "simulation"]),
    capability("sink.bits.null", "消费字节比特流而不产生外部副作用。", [BITS_IN], [], {"symbol_rate": parameter("number", "symbols/s", True, minimum=1)}, ["discard_bits"], "blocks_null_sink", "gr-blocks", acceptance("consumed_bits", "gt", 0, "bits"), ["sink", "simulation"]),
    capability("filter.channel.low_pass", "复数基带信道选择低通滤波。", [BB_IN], [BB_OUT], {"input_rate": parameter("number", "Hz", True, minimum=1), "output_rate": parameter("number", "Hz", True, minimum=1), "cutoff": parameter("number", "Hz", True, minimum=1), "transition": parameter("number", "Hz", True, minimum=1)}, ["low_pass", "channel_select"], "low_pass_filter", "gr-filter", acceptance("stopband_attenuation", "gte", 40, "dB"), ["filter", "baseband"]),
    capability("filter.audio.low_pass", "浮点音频抗混叠低通滤波。", [AUDIO_IN], [AUDIO_OUT], {"input_rate": parameter("number", "Hz", True, minimum=8000), "output_rate": parameter("number", "Hz", True, minimum=8000), "cutoff": parameter("number", "Hz", True, minimum=100)}, ["low_pass", "anti_alias"], "low_pass_filter", "gr-filter", acceptance("passband_ripple", "lte", 1, "dB"), ["filter", "audio"]),
    capability("rate_conversion.rational.audio", "以有理因子转换音频采样率。", [AUDIO_IN], [AUDIO_OUT], {"input_rate": parameter("number", "Hz", True, minimum=1), "output_rate": parameter("number", "Hz", True, minimum=1), "interpolation": parameter("integer", "", True, minimum=1), "decimation": parameter("integer", "", True, minimum=1)}, ["rational_resample"], "rational_resampler_xxx", "gr-filter", acceptance("rate_error", "lte", 0.001, "ratio"), ["rate", "audio"]),
    capability("mod.am.dsb_lc", "生成带载波双边带 AM 复包络。", [AUDIO_IN], [BB_OUT], {"input_rate": parameter("number", "Hz", True, minimum=8000), "output_rate": parameter("number", "Hz", True, minimum=8000), "modulation_index": parameter("number", "ratio", True, minimum=0, maximum=1)}, ["am_dsb_lc"], "blocks_add_const_vxx", "gr-blocks", acceptance("modulation_index_error", "lte", 0.02, "ratio"), ["modulation", "am"]),
    capability("demod.am.envelope", "用包络法解调带载波 DSB-LC AM。", [BB_IN], [AUDIO_OUT], {"input_rate": parameter("number", "Hz", True, minimum=8000), "output_rate": parameter("number", "Hz", True, minimum=8000)}, ["magnitude", "dc_block"], "blocks_complex_to_mag", "gr-blocks", acceptance("audio_snr", "gte", 30, "dB"), ["demodulation", "am", "envelope"]),
    capability("mod.fm.narrowband", "生成窄带 FM 复基带信号。", [AUDIO_IN], [BB_OUT], {"input_rate": parameter("number", "Hz", True, minimum=8000), "output_rate": parameter("number", "Hz", True, minimum=8000), "deviation": parameter("number", "Hz", True, minimum=100)}, ["frequency_modulate"], "analog_frequency_modulator_fc", "gr-analog", acceptance("deviation_error", "lte", 50, "Hz"), ["modulation", "fm", "narrowband"]),
    capability("demod.fm.narrowband", "用正交鉴频解调窄带 FM。", [BB_IN], [AUDIO_OUT], {"input_rate": parameter("number", "Hz", True, minimum=8000), "output_rate": parameter("number", "Hz", True, minimum=8000), "deviation": parameter("number", "Hz", True, minimum=100)}, ["quadrature_demodulate", "deemphasis"], "analog_quadrature_demod_cf", "gr-analog", acceptance("audio_snr", "gte", 25, "dB"), ["demodulation", "fm", "narrowband"]),
    capability("demod.fm.wideband", "解调单声道宽带 FM 复基带信号。", [BB_IN], [AUDIO_OUT], {"input_rate": parameter("number", "Hz", True, minimum=160000), "output_rate": parameter("number", "Hz", True, minimum=32000)}, ["wideband_fm_receive", "deemphasis"], "analog_wfm_rcv", "gr-analog", acceptance("audio_snr", "gte", 35, "dB"), ["demodulation", "fm", "wideband"]),
    capability("mod.psk.bpsk", "将比特映射为 BPSK 复符号。", [BITS_IN], [BB_OUT], {"symbol_rate": parameter("number", "symbols/s", True, minimum=1), "output_rate": parameter("number", "samples/s", True, minimum=1)}, ["map_bpsk"], "digital_chunks_to_symbols_xx", "gr-digital", acceptance("constellation_error", "lte", 0.001, "ratio"), ["modulation", "digital", "bpsk"]),
    capability("demod.psk.bpsk", "对 BPSK 复符号作硬判决。", [BB_IN], [BITS_OUT], {"input_rate": parameter("number", "samples/s", True, minimum=1), "symbol_rate": parameter("number", "symbols/s", True, minimum=1)}, ["decide_bpsk"], "digital_constellation_decoder_cb", "gr-digital", acceptance("ber", "lte", 0.01, "ratio"), ["demodulation", "digital", "bpsk"]),
    capability("mod.psk.qpsk", "将二比特符号映射为 QPSK 复符号。", [BITS_IN], [BB_OUT], {"symbol_rate": parameter("number", "symbols/s", True, minimum=1), "output_rate": parameter("number", "samples/s", True, minimum=1)}, ["map_qpsk"], "digital_chunks_to_symbols_xx", "gr-digital", acceptance("constellation_error", "lte", 0.001, "ratio"), ["modulation", "digital", "qpsk"]),
    capability("demod.psk.qpsk", "对 QPSK 复符号作硬判决。", [BB_IN], [BITS_OUT], {"input_rate": parameter("number", "samples/s", True, minimum=1), "symbol_rate": parameter("number", "symbols/s", True, minimum=1)}, ["decide_qpsk"], "digital_constellation_decoder_cb", "gr-digital", acceptance("ber", "lte", 0.01, "ratio"), ["demodulation", "digital", "qpsk"]),
    capability("channel.awgn", "对复基带信号施加可复现的加性高斯白噪声。", [BB_IN], [BB_OUT], {"input_rate": parameter("number", "samples/s", True, minimum=1), "output_rate": parameter("number", "samples/s", True, minimum=1), "noise_voltage": parameter("number", "linear", True, minimum=0), "seed": parameter("integer", "", False, default=0)}, ["add_awgn"], "channels_channel_model", "gr-channels", acceptance("noise_power_error", "lte", 1, "dB"), ["channel", "simulation"]),
]


def endpoint(name: str, maps_to: str, dtype: str, semantic: str, rate: str) -> dict:
    return {"name": name, "maps_to": maps_to, "domain": "stream", "dtype": dtype, "semantic": semantic, "rate": rate}


def fragment(record_id: str, summary: str, chain: list[tuple[str, str]], external_in: tuple, external_out: tuple, labels: list[str]) -> dict:
    nodes = [{"id": node_id, "capability": cap_id, "parameters": {}} for node_id, cap_id in chain]
    connections = [{"from": f"{chain[i][0]}.out", "to": f"{chain[i+1][0]}.in"} for i in range(len(chain) - 1)]
    return {
        "api_version": API, "kind": "Fragment",
        "metadata": {"id": record_id, "version": 1, "labels": labels},
        "spec": {
            "summary": summary,
            "external_inputs": [endpoint("in", f"{chain[0][0]}.in", *external_in)],
            "external_outputs": [endpoint("out", f"{chain[-1][0]}.out", *external_out)],
            "parameters": {}, "nodes": nodes, "connections": connections, "constraints": [],
            "acceptance": [acceptance("contract_checks_passed", "eq", 1, "boolean")],
        },
    }


FRAGMENTS = [
    fragment("fragment.receiver.am_envelope_audio", "AM 信道选择、包络解调、音频滤波及重采样。", [("channel_filter", "filter.channel.low_pass"), ("demod", "demod.am.envelope"), ("audio_filter", "filter.audio.low_pass"), ("resampler", "rate_conversion.rational.audio")], ("complex64", "baseband", "input_rate"), ("float32", "audio", "audio_rate"), ["receiver", "am"]),
    fragment("fragment.receiver.nbfm_audio", "NBFM 信道选择、鉴频、音频滤波及重采样。", [("channel_filter", "filter.channel.low_pass"), ("demod", "demod.fm.narrowband"), ("audio_filter", "filter.audio.low_pass"), ("resampler", "rate_conversion.rational.audio")], ("complex64", "baseband", "input_rate"), ("float32", "audio", "audio_rate"), ["receiver", "fm", "narrowband"]),
    fragment("fragment.receiver.wbfm_audio", "WBFM 信道选择、单声道解调、音频滤波及重采样。", [("channel_filter", "filter.channel.low_pass"), ("demod", "demod.fm.wideband"), ("audio_filter", "filter.audio.low_pass"), ("resampler", "rate_conversion.rational.audio")], ("complex64", "baseband", "input_rate"), ("float32", "audio", "audio_rate"), ["receiver", "fm", "wideband"]),
    fragment("fragment.transmitter.am_dsb_lc", "音频到 DSB-LC AM 复包络。", [("mod", "mod.am.dsb_lc")], ("float32", "audio", "audio_rate"), ("complex64", "baseband", "baseband_rate"), ["transmitter", "am"]),
    fragment("fragment.transmitter.nbfm", "音频到窄带 FM 复基带。", [("mod", "mod.fm.narrowband")], ("float32", "audio", "audio_rate"), ("complex64", "baseband", "baseband_rate"), ["transmitter", "fm", "narrowband"]),
    fragment("fragment.link.bpsk", "BPSK 调制、AWGN 信道和硬判决接收。", [("mod", "mod.psk.bpsk"), ("channel", "channel.awgn"), ("demod", "demod.psk.bpsk")], ("byte", "bits", "symbol_rate"), ("byte", "bits", "symbol_rate"), ["link", "bpsk"]),
    fragment("fragment.link.qpsk", "QPSK 调制、AWGN 信道和硬判决接收。", [("mod", "mod.psk.qpsk"), ("channel", "channel.awgn"), ("demod", "demod.psk.qpsk")], ("byte", "bits", "symbol_rate"), ("byte", "bits", "symbol_rate"), ["link", "qpsk"]),
    fragment("fragment.audio.conditioning", "音频低通及有理重采样。", [("audio_filter", "filter.audio.low_pass"), ("resampler", "rate_conversion.rational.audio")], ("float32", "audio", "input_rate"), ("float32", "audio", "output_rate"), ["audio", "filter", "rate"]),
]


def scenario(record_id: str, summary: str, operation: str, source: str, fragments: list[str], sink: str, required_parameters: list[str], modules: list[str], utterances: list[str], metric: dict, *, hardware: bool = False, drivers: list[str] | None = None, alternatives: list[str] | None = None) -> dict:
    questions = {
        "center_frequency": "需要接收的中心频率是多少 Hz？",
        "input_path": "输入文件路径是什么？",
        "output_path": "输出文件路径是什么？",
        "sample_rate": "输入采样率是多少 Hz？",
    }
    definitions = {
        "center_frequency": parameter("number", "Hz", True, minimum=100000, maximum=6000000000),
        "input_path": parameter("string", "path", True),
        "output_path": parameter("string", "path", True),
        "sample_rate": parameter("number", "Hz", True, minimum=8000, maximum=20000000),
    }
    return {
        "api_version": API, "kind": "Scenario",
        "metadata": {"id": record_id, "version": 1, "labels": record_id.split(".")[1:]},
        "spec": {
            "summary": summary, "operation": operation,
            "source": {"ref": source, "parameters": {}},
            "fragments": [{"ref": item, "parameters": {}} for item in fragments],
            "capabilities": [], "sink": {"ref": sink, "parameters": {}},
            "parameters": {name: definitions[name] for name in required_parameters},
            "required_parameters": required_parameters,
            "questions": {name: questions.get(name, f"请提供 {name}。") for name in required_parameters},
            "requires_hardware": hardware, "required_modules": modules,
            "hardware_drivers": drivers or [], "alternatives": alternatives or [], "acceptance": [metric], "utterances": utterances,
        },
    }


SCENARIOS = [
    scenario("scenario.simulation.am_loopback", "音频单音经 DSB-LC AM 调制后做包络解调。", "simulation", "source.tone.audio", ["fragment.transmitter.am_dsb_lc", "fragment.receiver.am_envelope_audio"], "sink.audio", [], ["gr-analog", "gr-blocks", "gr-filter", "gr-audio"], ["做一个 AM 调制解调仿真环回", "生成 1 kHz 音频并用包络检波恢复", "验证 DSB-LC AM 的发送和接收链路", "搭建无需硬件的 AM 回环测试", "把音频调成 AM 再解调到声卡"], acceptance("audio_snr", "gte", 30, "dB")),
    scenario("scenario.file.am_iq_to_wav", "从复数 IQ 文件解调 DSB-LC AM 并写入 WAV。", "file_processing", "source.file.iq", ["fragment.receiver.am_envelope_audio"], "sink.file.wav", ["input_path", "output_path", "sample_rate"], ["gr-blocks", "gr-filter"], ["把 AM IQ 文件解调成 WAV", "对录制的调幅信号做包络检波并保存音频", "读取 complex64 文件输出单声道 wav", "从 IQ 采样中恢复 AM 广播音频", "离线处理 DSB-LC 录波文件"], acceptance("output_duration_error", "lte", 0.01, "ratio")),
    scenario("scenario.simulation.nbfm_loopback", "音频单音经 NBFM 调制、AWGN 信道后解调。", "simulation", "source.tone.audio", ["fragment.transmitter.nbfm", "fragment.receiver.nbfm_audio"], "sink.audio", [], ["gr-analog", "gr-blocks", "gr-filter", "gr-audio"], ["做一个窄带 FM 仿真回环", "测试 NBFM 调制和鉴频解调", "生成音频并通过窄带调频链路", "无需 SDR 验证 NBFM 接收机", "搭建带音频输出的 NBFM loopback"], acceptance("audio_snr", "gte", 25, "dB")),
    scenario("scenario.file.wbfm_iq_decode", "从复数 IQ 文件解调单声道 WBFM 音频。", "file_processing", "source.file.iq", ["fragment.receiver.wbfm_audio"], "sink.file.wav", ["input_path", "output_path", "sample_rate"], ["gr-analog", "gr-blocks", "gr-filter"], ["把宽带 FM IQ 文件解调为 WAV", "离线恢复调频广播的单声道音频", "读取复数录波并做 WBFM 解调", "从 IQ 文件提取 FM 广播音频", "不用硬件处理 WBFM 采样文件"], acceptance("audio_snr", "gte", 30, "dB")),
    scenario("scenario.usrp.wbfm_receiver", "使用 UHD 设备接收并播放单声道 WBFM。", "receive", "source.sdr.uhd", ["fragment.receiver.wbfm_audio"], "sink.audio", ["center_frequency"], ["gr-uhd", "gr-analog", "gr-blocks", "gr-filter", "gr-audio"], ["用 USRP 收听 99.3 MHz 调频广播", "搭一个 B210 宽带 FM 接收机", "通过 UHD 接收广播 FM 并播放", "我要用 USRP 做单声道 WBFM 接收", "从 SDR 接收调频台输出到声卡"], acceptance("audio_snr", "gte", 25, "dB"), hardware=True, drivers=["uhd"], alternatives=["scenario.file.wbfm_iq_decode"]),
    scenario("scenario.simulation.bpsk_link", "可复现比特源通过 BPSK AWGN 链路到硬判决接收。", "simulation", "source.bits.random", ["fragment.link.bpsk"], "sink.bits.null", [], ["gr-blocks", "gr-digital", "gr-channels"], ["仿真一个 BPSK 基础链路", "测试 BPSK 在高斯白噪声下的误码率", "生成随机比特并做 BPSK 收发", "搭建无需硬件的 BPSK 通信系统", "验证 BPSK 星座硬判决"], acceptance("ber", "lte", 0.01, "ratio")),
    scenario("scenario.simulation.qpsk_link", "可复现比特源通过 QPSK AWGN 链路到硬判决接收。", "simulation", "source.bits.random", ["fragment.link.qpsk"], "sink.bits.null", [], ["gr-blocks", "gr-digital", "gr-channels"], ["仿真一个 QPSK 基础链路", "测试 QPSK 在 AWGN 下的误码率", "生成随机符号并做 QPSK 收发", "搭建无需 SDR 的 QPSK 通信系统", "验证 QPSK 星座映射和判决"], acceptance("ber", "lte", 0.01, "ratio")),
    scenario("scenario.file.audio_filter_resample", "读取 WAV、低通滤波、重采样后写回 WAV。", "file_processing", "source.file.wav", ["fragment.audio.conditioning"], "sink.file.wav", ["input_path", "output_path"], ["gr-blocks", "gr-filter"], ["把 WAV 低通后重采样", "处理音频文件并转换采样率", "读取 wav 滤除高频再保存", "将音频重采样为 48 kHz", "对声音文件做低通和有理抽取"], acceptance("output_duration_error", "lte", 0.01, "ratio")),
]


def dump_yaml(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")


def main() -> None:
    for item in CAPABILITIES:
        dump_yaml(ROOT / "catalog/capabilities" / f"{item['metadata']['id']}.yaml", item)
    for item in FRAGMENTS:
        dump_yaml(ROOT / "catalog/fragments" / f"{item['metadata']['id']}.yaml", item)
    for item in SCENARIOS:
        directory = ROOT / "catalog/scenarios" / item["metadata"]["id"]
        dump_yaml(directory / "scenario.yaml", item)
        expected = {
            "status": "supported",
            "matched_scenario": item["metadata"]["id"],
            "requires_hardware": item["spec"]["requires_hardware"],
            "missing_parameters": [],
        }
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    dump_yaml(ROOT / "config/version_matrix.yaml", {
        "api_version": API,
        "matrix_version": 1,
        "supported": {
            "gnuradio": ["3.10.9.2"],
            "python": ["3.10", "3.11", "3.12"],
            "modules": {name: {"required": False, "gnuradio": ["3.10.9.2"]} for name in ["gr-analog", "gr-audio", "gr-blocks", "gr-channels", "gr-digital", "gr-filter", "gr-uhd"]},
        },
        "unsupported": {"gnuradio_major": ["4"], "embedded_python_block": True, "complex_oot_generation": True},
    })
    dump_yaml(ROOT / "config/safety_policy.yaml", {
        "api_version": API,
        "policy_version": 1,
        "allowed_operations": ["simulation", "receive", "file_processing"],
        "approval_required_operations": ["transmit"],
        "denied_operations": ["arbitrary_code"],
        "notes": ["RF transmission always requires an explicit external approval token.", "Semantic-agent output is untrusted input to ScopeJudge."],
    })


if __name__ == "__main__":
    main()
