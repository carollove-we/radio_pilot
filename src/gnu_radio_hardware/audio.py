"""ALSA configuration-space queries; never commit parameters or write samples."""

import ctypes as ct
import ctypes.util
import os
import sys


def output_device(name):
    from gnuradio import gr

    prefs = gr.prefs()
    module = prefs.get_string("audio", "audio_module", "auto")
    if module not in {"auto", "alsa"} or not sys.platform.startswith("linux"):
        raise ValueError(
            f"audio_sink preflight requires Linux ALSA; configured backend: {module}"
        )
    return name or prefs.get_string("audio_alsa", "default_output_device", "default")


def query(request, mark):
    library = ctypes.util.find_library("asound")
    if not library:
        raise ImportError("ALSA libasound is not installed")
    api = ct.CDLL(library)
    # Explicit signatures are required: opaque pointers must never be truncated.
    signatures = {
        "snd_pcm_open": (
            [ct.POINTER(ct.c_void_p), ct.c_char_p, ct.c_int, ct.c_int],
            ct.c_int,
        ),
        "snd_pcm_close": ([ct.c_void_p], ct.c_int),
        "snd_pcm_hw_params_malloc": ([ct.POINTER(ct.c_void_p)], ct.c_int),
        "snd_pcm_hw_params_free": ([ct.c_void_p], None),
        "snd_pcm_hw_params_any": ([ct.c_void_p, ct.c_void_p], ct.c_int),
        "snd_pcm_hw_params_set_channels": (
            [ct.c_void_p, ct.c_void_p, ct.c_uint],
            ct.c_int,
        ),
        "snd_pcm_hw_params_test_rate": (
            [ct.c_void_p, ct.c_void_p, ct.c_uint, ct.c_int],
            ct.c_int,
        ),
        "snd_strerror": ([ct.c_int], ct.c_char_p),
    }
    for name, (args, result) in signatures.items():
        fn = getattr(api, name)
        fn.argtypes, fn.restype = args, result
    mark("driver_installed", True, "ALSA libasound loaded")
    pcm, params = ct.c_void_p(), ct.c_void_p()

    def check(code):
        if code < 0:
            message = api.snd_strerror(code).decode(errors="replace")
            if code in {-1, -13}:
                raise PermissionError(message)
            raise ValueError(message)

    try:
        # PLAYBACK + NONBLOCK. No snd_pcm_hw_params, prepare/start/write calls.
        check(api.snd_pcm_open(ct.byref(pcm), request["pcm"].encode(), 0, 1))
        mark("device_accessible", True, {"pcm": request["pcm"]})
        mark(
            "permissions_valid", True, {"device_opened_by_effective_uid": os.geteuid()}
        )
        check(api.snd_pcm_hw_params_malloc(ct.byref(params)))
        check(api.snd_pcm_hw_params_any(pcm, params))
        count = len(request["channels"])
        # Constrain the in-memory capability space, not the device. Test rate
        # against this channel count so two individually valid values cannot pass.
        channels_ok = api.snd_pcm_hw_params_set_channels(pcm, params, count) >= 0
        rate_ok = (
            channels_ok
            and api.snd_pcm_hw_params_test_rate(
                pcm, params, int(request["sample_rate_hz"]), 0
            )
            >= 0
        )
        mark("channel_supported", channels_ok, {"requested_channels": count})
        mark(
            "sample_rate_supported",
            rate_ok,
            {"requested_hz": request["sample_rate_hz"], "channels": count},
        )
        mark(
            "frequency_supported",
            True,
            {
                "applicable": False,
                "reason": "Audio playback has no RF center frequency",
            },
        )
    finally:
        if params.value:
            api.snd_pcm_hw_params_free(params)
        if pcm.value:
            api.snd_pcm_close(pcm)
