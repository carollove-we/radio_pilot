#!/usr/bin/env python3
"""Generate and verify the frozen L1 input files and evaluator truth."""

import argparse
import hashlib
import json
import tempfile
import wave
from pathlib import Path

import numpy as np


DATA = Path(__file__).resolve().parent / 'data'
IQ_RATE = 1_000_000
TONE_SAMPLES = 262_144
AUDIO_RATE = 48_000
AUDIO_SAMPLES = 96_000
BURST_SEED = 42


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def complex_noise(rng, samples):
    real = rng.standard_normal(samples, dtype=np.float32)
    imag = rng.standard_normal(samples, dtype=np.float32)
    return (real + 1j * imag) / np.float32(np.sqrt(2))


def power(samples):
    return float(np.mean(np.abs(samples) ** 2, dtype=np.float64))


def tones(frequencies, amplitudes, rate, count):
    times = np.arange(count) / rate
    return sum(a * np.exp(2j * np.pi * f * times) for f, a in zip(frequencies, amplitudes))


def occupied_bandwidth(samples, rate):
    spectrum = np.fft.fftshift(np.abs(np.fft.fft(samples)) ** 2)
    frequencies = np.fft.fftshift(np.fft.fftfreq(samples.size, d=1 / rate))
    cdf = np.cumsum(spectrum)
    low, high = np.searchsorted(cdf, cdf[-1] * np.array([0.005, 0.995]))
    return float(frequencies[high] - frequencies[low])


def burst(rng, duration_samples, bandwidth_hz, center_hz):
    freqs = np.fft.fftfreq(duration_samples, d=1 / IQ_RATE)
    active = np.abs(freqs) < bandwidth_hz / 2
    spectrum = np.zeros(duration_samples, dtype=np.complex64)
    spectrum[active] = complex_noise(rng, int(np.count_nonzero(active)))
    signal = np.fft.ifft(spectrum)
    ramp = np.sin(np.linspace(0, np.pi / 2, IQ_RATE // 1000)) ** 2
    signal[:ramp.size] *= ramp
    signal[-ramp.size:] *= ramp[::-1]
    return signal * np.exp(2j * np.pi * center_hz * np.arange(duration_samples) / IQ_RATE)


def write_data(directory):
    entries = []

    def register(path, task, rate, count, fmt):
        entries.append({'task': task, 'path': path.name, 'sample_rate_hz': rate,
                        'sample_count': count, 'format': fmt,
                        'bytes': path.stat().st_size, 'sha256': sha256(path)})

    def write_iq(name, task, samples):
        path = directory / name
        samples.astype('<c8').tofile(path)
        register(path, task, IQ_RATE, samples.size, 'cf32_le')

    s01_freqs = [-120_000, 80_000]
    s01_tones = tones(s01_freqs, [0.65, 0.40], IQ_RATE, TONE_SAMPLES)
    noise = complex_noise(np.random.default_rng(4101), TONE_SAMPLES)
    noise *= np.sqrt(power(s01_tones) / (100 * power(noise)))
    write_iq('S01.cf32', 'S01', s01_tones + noise)
    s02_freqs = [50_000, 200_000]
    s02_amps = [0.65, 0.60]
    write_iq('S02.cf32', 'S02', tones(s02_freqs, s02_amps, IQ_RATE, TONE_SAMPLES))

    time = np.arange(AUDIO_SAMPLES) / AUDIO_RATE
    audio = 0.54 * np.sin(2 * np.pi * 1000 * time)
    audio += 0.23 * np.sin(2 * np.pi * 3000 * time + 0.3)
    # Fade the boundaries and vary the envelope to disambiguate the alignment.
    audio *= 0.86 + 0.14 * np.cos(2 * np.pi * 1.25 * time)
    ramp = np.sin(np.linspace(0, np.pi / 2, AUDIO_RATE // 20)) ** 2
    audio[:ramp.size] *= ramp
    audio[-ramp.size:] *= ramp[::-1]
    pcm = np.rint(32767 * audio).astype('<i2')
    wav_path = directory / 'S03.wav'
    with wave.open(str(wav_path), 'wb') as stream:
        stream.setparams((1, 2, AUDIO_RATE, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm.tobytes())
    register(wav_path, 'S03', AUDIO_RATE, AUDIO_SAMPLES, 'wav_pcm16le_mono')

    rng = np.random.default_rng(BURST_SEED)
    durations_ms = rng.permutation(np.resize(np.arange(100, 301, 20), 100))
    centers_hz = np.r_[np.arange(-310_000, -64_000, 1000), np.arange(65_000, 311_000, 1000)]
    clips = []
    samples_per_ms = IQ_RATE // 1000
    clip_samples = 4200 * samples_per_ms
    for clip in range(10):
        name = f'S04-{clip + 1:02d}.cf32'
        mixture = complex_noise(rng, clip_samples)
        events, windows = [], []
        for event in range(10):
            origin_ms = 420 * event
            duration_ms = int(durations_ms[clip * 10 + event])
            delay_ms = int(rng.integers(100, 401 - duration_ms))
            start = (origin_ms + delay_ms) * samples_per_ms
            stop = start + duration_ms * samples_per_ms
            center = int(rng.choice(centers_hz))
            nominal_bw = 6000 * int(rng.integers(5, 16))
            signal = burst(rng, stop - start, nominal_bw, center)
            noise_power = power(mixture[start:stop])
            signal *= np.sqrt(10 * noise_power / power(signal))
            events.append({'start_sample': start, 'end_sample': stop,
                           'start_s': start / IQ_RATE, 'end_s': stop / IQ_RATE,
                           'center_frequency_hz': center,
                           'occupied_bandwidth_hz': occupied_bandwidth(signal, IQ_RATE),
                           'nominal_bandwidth_hz': nominal_bw,
                           'snr_db': float(10 * np.log10(power(signal) / noise_power))})
            mixture[start:stop] += signal.astype(np.complex64)
            windows.append({'start_s': origin_ms / 1000, 'end_s': (origin_ms + 80) / 1000})
        write_iq(name, 'S04', mixture)
        clips.append({'input': name, 'events': events, 'noise_windows': windows})

    truth = {
        'S01': {'seed': 4101, 'fft_size': 4096, 'peak_frequencies_hz': s01_freqs,
                'snr_db': float(10 * np.log10(power(s01_tones) / power(noise)))},
        'S02': {'input_frequencies_hz': s02_freqs, 'input_amplitudes': s02_amps,
                'output_rate_hz': IQ_RATE // 4, 'output_sample_count': TONE_SAMPLES // 4,
                'desired_frequency_hz': 50_000, 'aliased_interference_hz': -50_000},
        'S03': {'tones_hz': [1000, 3000], 'audio_rate_hz': AUDIO_RATE,
                'audio_samples': AUDIO_SAMPLES, 'iq_rate_hz': 480_000,
                'iq_samples': 960_000, 'max_deviation_hz': 75_000},
        'S04': {'seed': BURST_SEED, 'sample_rate_hz': IQ_RATE, 'samples_per_clip': clip_samples,
                'event_count': 100, 'noise_window_count': 100, 'clips': clips},
    }
    truth_path = directory / 'truth.json'
    write_json(truth_path, truth)
    write_json(directory / 'manifest.json', {
        'format_version': 1, 'generator_numpy_version': np.__version__,
        'files': entries, 'truth_sha256': sha256(truth_path),
    })


def verify(directory):
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    truth = directory / 'truth.json'
    if sha256(truth) != manifest['truth_sha256']:
        raise ValueError('truth.json checksum mismatch')
    for item in manifest['files']:
        path = directory / item['path']
        if path.stat().st_size != item['bytes'] or sha256(path) != item['sha256']:
            raise ValueError(f'input checksum or size mismatch: {path.name}')
        if item['format'] == 'cf32_le':
            if item['bytes'] != 8 * item['sample_count']:
                raise ValueError(f'CF32 sample count mismatch: {path.name}')
        else:
            with wave.open(str(path), 'rb') as wav:
                actual = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes())
            if actual != (1, 2, item['sample_rate_hz'], item['sample_count']):
                raise ValueError(f'WAV format or sample count mismatch: {path.name}')
    total = sum(item['bytes'] for item in manifest['files'])
    print(f"Verified {len(manifest['files'])} L1 inputs ({total:,} bytes) and truth.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('generate', 'verify'))
    parser.add_argument('--data-dir', type=Path, default=DATA)
    args = parser.parse_args()
    if args.action == 'generate':
        args.data_dir.mkdir(parents=True, exist_ok=True)
        if any(path.suffix in ('.cf32', '.wav', '.json') for path in args.data_dir.iterdir()):
            parser.error('data directory already contains inputs or metadata; choose an empty --data-dir')
        with tempfile.TemporaryDirectory(dir=args.data_dir) as scratch:
            staged = Path(scratch)
            write_data(staged)
            for path in sorted(staged.iterdir(), key=lambda p: p.name == 'manifest.json'):
                path.rename(args.data_dir / path.name)
    verify(args.data_dir)


if __name__ == '__main__':
    main()
