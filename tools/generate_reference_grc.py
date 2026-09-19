#!/usr/bin/env python3
"""Generate the eight hand-reviewed GNU Radio 3.10.9.2 reference graphs."""
from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def states(x: int, y: int) -> dict:
    return {"bus_sink": False, "bus_source": False, "bus_structure": None, "coordinate": [x, float(y)], "rotation": 0, "state": "enabled"}


def block(name: str, block_id: str, parameters: dict, x: int, y: int = 180) -> dict:
    return {"name": name, "id": block_id, "parameters": {key: str(value) for key, value in parameters.items()}, "states": states(x, y)}


def variable(name: str, value: str, x: int) -> dict:
    return block(name, "variable", {"comment": "", "value": value}, x, 20)


def options(record_id: str, title: str) -> dict:
    return {
        "parameters": {
            "author": "GNU Radio Agent phase-0 reference",
            "catch_exceptions": "True", "category": "[Phase 0 References]", "cmake_opt": "", "comment": "",
            "copyright": "", "description": "Executable comparison graph; not consumed by the phase-0 catalog validator.",
            "gen_cmake": "Off", "gen_linking": "dynamic", "generate_options": "no_gui", "hier_block_src_path": ".:",
            "id": record_id.replace(".", "_"), "max_nouts": "0", "output_language": "python", "placement": "(0,0)",
            "qt_qss_theme": "", "realtime_scheduling": "", "run": "False", "run_command": "{python} -u {filename}",
            "run_options": "prompt", "sizing_mode": "fixed", "thread_safe_setters": "", "title": title,
        },
        "states": states(16, 12),
    }


def graph(record_id: str, title: str, blocks: list[dict], connections: list[list[str]]) -> dict:
    return {"options": options(record_id, title), "blocks": blocks, "connections": connections, "metadata": {"file_format": 1}}


def sig_source(name: str, dtype: str, rate: str, frequency: str, amplitude: str, offset: str, x: int) -> dict:
    return block(name, "analog_sig_source_x", {"type": dtype, "samp_rate": rate, "waveform": "analog.GR_COS_WAVE", "freq": frequency, "amp": amplitude, "offset": offset, "phase": "0", "showports": "False", "affinity": "", "alias": "", "comment": "", "maxoutbuf": "0", "minoutbuf": "0"}, x)


def throttle(name: str, dtype: str, rate: str, x: int) -> dict:
    return block(name, "blocks_throttle", {"type": dtype, "samples_per_second": rate, "vlen": "1", "ignoretag": "True", "affinity": "", "alias": "", "comment": "", "maxoutbuf": "0", "minoutbuf": "0"}, x)


def null_sink(name: str, dtype: str, x: int) -> dict:
    return block(name, "blocks_null_sink", {"type": dtype, "vlen": "1", "num_inputs": "1", "bus_structure_sink": "[[0,],]", "affinity": "", "alias": "", "comment": "", "maxoutbuf": "0", "minoutbuf": "0"}, x)


def wav_sink(name: str, rate: str, x: int) -> dict:
    return block(name, "blocks_wavfile_sink", {"file": "'output.wav'", "nchan": "1", "samp_rate": rate, "format": "FORMAT_WAV", "bits_per_sample1": "FORMAT_PCM_16", "bits_per_sample2": "FORMAT_PCM_16", "bits_per_sample3": "FORMAT_VORBIS", "bits_per_sample4": "FORMAT_PCM_16", "append": "False", "affinity": "", "alias": "", "comment": "", "maxoutbuf": "0", "minoutbuf": "0"}, x)


def common_params(**specific: str) -> dict:
    return {"affinity": "", "alias": "", "comment": "", "maxoutbuf": "0", "minoutbuf": "0", **specific}


def build_graphs() -> dict[str, tuple[dict, str]]:
    result: dict[str, tuple[dict, str]] = {}

    record_id = "scenario.simulation.am_loopback"
    blocks = [variable("samp_rate", "48000", 120), sig_source("audio", "float", "samp_rate", "1000", "0.4", "0", 80), block("carrier_offset", "blocks_add_const_vxx", common_params(type="float", const="1.0", vlen="1"), 270), block("to_complex", "blocks_float_to_complex", common_params(vlen="1"), 450), block("envelope", "blocks_complex_to_mag", common_params(vlen="1"), 620), throttle("pace", "float", "samp_rate", 790), null_sink("audio_out", "float", 960)]
    conns = [["audio", "0", "carrier_offset", "0"], ["carrier_offset", "0", "to_complex", "0"], ["to_complex", "0", "envelope", "0"], ["envelope", "0", "pace", "0"], ["pace", "0", "audio_out", "0"]]
    result[record_id] = (graph(record_id, "AM DSB-LC envelope loopback", blocks, conns), "Baseband DSB-LC envelope reference. The unconnected quadrature input is zero.")

    record_id = "scenario.file.am_iq_to_wav"
    blocks = [variable("samp_rate", "48000", 120), block("iq_file", "blocks_file_source", common_params(file="'input.iq'", type="complex", repeat="False", vlen="1", begin_tag="pmt.PMT_NIL", offset="0", length="0"), 80), block("envelope", "blocks_complex_to_mag", common_params(vlen="1"), 310), throttle("pace", "float", "samp_rate", 530), wav_sink("wav_out", "samp_rate", 750)]
    conns = [["iq_file", "0", "envelope", "0"], ["envelope", "0", "pace", "0"], ["pace", "0", "wav_out", "0"]]
    result[record_id] = (graph(record_id, "AM IQ file to WAV", blocks, conns), "Compile-time reference. Replace input.iq before runtime; complex64 interleaved input is assumed.")

    record_id = "scenario.simulation.nbfm_loopback"
    blocks = [variable("samp_rate", "48000", 120), variable("deviation", "2500", 280), sig_source("audio", "float", "samp_rate", "1000", "0.5", "0", 80), block("fm_mod", "analog_frequency_modulator_fc", common_params(sensitivity="2*math.pi*deviation/samp_rate"), 300), block("fm_demod", "analog_quadrature_demod_cf", common_params(gain="samp_rate/(2*math.pi*deviation)"), 520), throttle("pace", "float", "samp_rate", 750), null_sink("audio_out", "float", 950)]
    conns = [["audio", "0", "fm_mod", "0"], ["fm_mod", "0", "fm_demod", "0"], ["fm_demod", "0", "pace", "0"], ["pace", "0", "audio_out", "0"]]
    result[record_id] = (graph(record_id, "NBFM simulation loopback", blocks, conns), "NBFM modulation and quadrature-demodulation reference with 2.5 kHz deviation.")

    record_id = "scenario.file.wbfm_iq_decode"
    blocks = [variable("quad_rate", "240000", 120), variable("audio_rate", "48000", 280), block("iq_file", "blocks_file_source", common_params(file="'input.iq'", type="complex", repeat="False", vlen="1", begin_tag="pmt.PMT_NIL", offset="0", length="0"), 80), block("wbfm", "analog_wfm_rcv", common_params(quad_rate="quad_rate", audio_decimation="5"), 340), wav_sink("wav_out", "audio_rate", 620)]
    conns = [["iq_file", "0", "wbfm", "0"], ["wbfm", "0", "wav_out", "0"]]
    result[record_id] = (graph(record_id, "WBFM IQ file decode", blocks, conns), "Compile-time reference for mono WBFM. Replace input.iq before runtime.")

    record_id = "scenario.usrp.wbfm_receiver"
    blocks = [variable("quad_rate", "240000", 120), sig_source("simulated_rf", "complex", "quad_rate", "10000", "1", "0", 80), throttle("pace", "complex", "quad_rate", 300), block("wbfm", "analog_wfm_rcv", common_params(quad_rate="quad_rate", audio_decimation="5"), 520), null_sink("audio_out", "float", 760)]
    conns = [["simulated_rf", "0", "pace", "0"], ["pace", "0", "wbfm", "0"], ["wbfm", "0", "audio_out", "0"]]
    result[record_id] = (graph(record_id, "USRP WBFM receiver CI simulation", blocks, conns), "Hardware-free CI baseline for the WBFM processing shape. It intentionally replaces UHD input with a paced synthetic complex source.")

    for modulation, constellation in (("bpsk", "digital.constellation_bpsk().base()"), ("qpsk", "digital.constellation_qpsk().base()")):
        record_id = f"scenario.simulation.{modulation}_link"
        blocks = [variable("samp_rate", "10000", 120), variable("constellation", constellation, 300), block("bits", "blocks_vector_source_x", common_params(type="byte", vector="(0,1,1,0,1,0,0,1)", tags="[]", repeat="True", vlen="1"), 80), block("encoder", "digital_constellation_encoder_bc", common_params(constellation="constellation"), 300), block("channel", "channels_channel_model", common_params(noise_voltage="0.01", freq_offset="0.0", epsilon="1.0", taps="[1.0]", seed="0", block_tags="False"), 500), block("decoder", "digital_constellation_decoder_cb", common_params(constellation="constellation"), 700), throttle("pace", "byte", "samp_rate", 880), null_sink("bits_out", "byte", 1060)]
        conns = [["bits", "0", "encoder", "0"], ["encoder", "0", "channel", "0"], ["channel", "0", "decoder", "0"], ["decoder", "0", "pace", "0"], ["pace", "0", "bits_out", "0"]]
        result[record_id] = (graph(record_id, f"{modulation.upper()} AWGN link", blocks, conns), f"Unshaped {modulation.upper()} constellation encode/AWGN/hard-decode reference.")

    record_id = "scenario.file.audio_filter_resample"
    blocks = [variable("input_rate", "48000", 120), variable("output_rate", "32000", 280), block("wav_in", "blocks_wavfile_source", common_params(file="'input.wav'", repeat="False", nchan="1"), 80), block("resample", "rational_resampler_xxx", common_params(type="fff", interp="2", decim="3", taps="[]", fbw="0"), 340), throttle("pace", "float", "output_rate", 570), wav_sink("wav_out", "output_rate", 790)]
    conns = [["wav_in", "0", "resample", "0"], ["resample", "0", "pace", "0"], ["pace", "0", "wav_out", "0"]]
    result[record_id] = (graph(record_id, "Audio rational resampling", blocks, conns), "Compile-time reference. Replace input.wav before runtime; 48 kHz is converted to 32 kHz.")
    return result


def main() -> None:
    for record_id, (document, note) in build_graphs().items():
        directory = ROOT / "catalog/scenarios" / record_id / "gnuradio-3.10.9.2"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "simulation.grc").write_text(yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")
        (directory / "README.md").write_text(
            f"# {record_id}\n\n{note}\n\n"
            "Validation: `grcc -o <temporary-directory> simulation.grc`. "
            "This graph is an executable comparison artifact and is not an input to the phase-0 catalog validators.\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
