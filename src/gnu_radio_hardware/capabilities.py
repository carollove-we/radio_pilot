"""The preflight adapters' public, read-only planning contract."""

UHD_BLOCKS = ("uhd_usrp_source", "uhd_usrp_sink")
AUDIO_BLOCKS = ("audio_sink",)


def backend_for(block_id):
    if block_id in UHD_BLOCKS:
        return "uhd"
    if block_id.startswith("soapy_") and block_id.endswith(("_source", "_sink")):
        return "soapy"
    if block_id in AUDIO_BLOCKS:
        return "alsa"
    return None


def overview():
    return {
        "adapters": {
            "uhd": {
                "blocks": list(UHD_BLOCKS),
                "requires": "One scanned driver/serial; single motherboard, default clock/subdevice",
            },
            "soapy": {
                "blocks": "soapy_*_source / soapy_*_sink, including generic Soapy",
                "requires": "One scanned driver/serial; identity-only device arguments",
            },
            "alsa": {
                "blocks": list(AUDIO_BLOCKS),
                "requires": "Scanned playback PCM, supported sample rate and input count",
                "default_output": "Empty device_name uses GNU Radio audio_alsa.default_output_device (normally default); bind the corresponding scanned PCM",
            },
        },
        "checks": [
            "driver_installed",
            "device_accessible",
            "frequency_supported",
            "sample_rate_supported",
            "channel_supported",
            "permissions_valid",
            "runtime_environment_ready",
        ],
        "policy": "Read-only capability queries; frequency is not applicable to audio. Unsupported adapters/configurations block execution. A passing preflight still requires explicit operator execution approval.",
    }


def plan(ir, index, environment):
    from .configuration import requests

    devices, errors = requests(ir, index, environment)
    return {
        "capabilities": overview(),
        "requests": devices,
        "configuration_errors": errors,
        "hardware_access_performed": False,
    }
