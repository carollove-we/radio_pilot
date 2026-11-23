"""Check effective device settings before starting an approved stream."""

from .probe_worker import same


def effective_configuration(graph, requests):
    observations = []
    for r in requests:
        if r["backend"] == "iio":
            from .iio import readback

            observations.extend(readback(r))
            continue
        block = getattr(graph, r["node_id"])
        if r["backend"] == "alsa":
            observations.append(
                {
                    "node_id": r["node_id"],
                    "direction": "playback",
                    "pcm": r["pcm"],
                    "sample_rate_hz": r["sample_rate_hz"],
                    "channels": len(r["channels"]),
                    "identity_basis": "approved generated parameters and pre-construction preflight; no audio driver readback",
                }
            )
            continue
        for logical, physical in enumerate(r["channels"]):
            if r["backend"] == "uhd":
                rate, freq = block.get_samp_rate(), block.get_center_freq(logical)
                serial = block.get_usrp_info(logical).get("mboard_serial")
                if serial != r["serial"]:
                    raise ValueError("opened UHD device identity differs from approval")
            else:
                rate, freq = (
                    block.get_sample_rate(physical),
                    block.get_frequency(physical),
                )
                info = (
                    dict(block.get_hardware_info())
                    if hasattr(block, "get_hardware_info")
                    else {}
                )
                if info.get("serial") and info["serial"] != r["serial"]:
                    raise ValueError(
                        "opened Soapy device identity differs from approval"
                    )
            observations.append(
                {
                    "node_id": r["node_id"],
                    "direction": r["direction"],
                    "channel": physical,
                    "sample_rate_hz": rate,
                    "frequency_hz": freq,
                    "identity_basis": "driver readback"
                    if r["backend"] == "uhd"
                    else "approved selectors and fresh preflight",
                }
            )
            if not same(rate, r["sample_rate_hz"]) or not same(
                freq, r["frequencies_hz"][logical]
            ):
                raise ValueError(
                    "driver coerced frequency/sample rate; stream was not started"
                )
    return observations
