"""The preflight adapters' public, read-only planning contract."""

UHD_BLOCKS = ("uhd_usrp_source", "uhd_usrp_sink")
AUDIO_BLOCKS = ("audio_sink",)
IIO_BLOCKS = ("iio_fmcomms2_source", "iio_fmcomms2_sink", "iio_pluto_source", "iio_pluto_sink")


def backend_for(block_id):
    if block_id in UHD_BLOCKS:
        return "uhd"
    if block_id in IIO_BLOCKS:
        return "iio"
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
            "iio": {
                "blocks": list(IIO_BLOCKS),
                "requires": "Scanned explicit IIO URI; AD9361/AD9363 PHY and matching IQ stream channels; hardware serial checked when reported",
                "discovery": "USB/network scan, or environment_scan iio_uris for explicit ip:host/usb:device/local: connections; scan also records read-only rf_capabilities (frequency_available, sampling_frequency_available, and current FIR enable/ratio/taps/group-delay status)",
                "sample_rate": "Read-only advertised current driver/FIR capabilities checked during original review and preflight; unverified filter-dependent rates block review clearance and preflight",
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
