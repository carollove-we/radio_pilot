#!/usr/bin/env python3
"""Score DSP outputs from L1. Run outside the agent's workspace."""

import argparse
import itertools
import json
import wave
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment
from scipy.signal import correlate, find_peaks

from datasets import DATA, IQ_RATE, power


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def read_iq(path, count):
    size = path.stat().st_size
    if size != count * 8:
        raise ValueError(f'{path.name}: expected {count} CF32 samples ({count * 8} bytes), got {size} bytes')
    values = np.fromfile(path, dtype='<c8')
    if not np.isfinite(values).all():
        raise ValueError(f'{path.name}: non-finite samples')
    return values


def read_pcm16(path, rate):
    with wave.open(str(path), 'rb') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, rate, 'NONE'):
            raise ValueError(f'{path.name}: expected mono PCM16 WAV at {rate} Hz')
        values = np.frombuffer(wav.readframes(wav.getnframes()), dtype='<i2')
        if values.size != wav.getnframes():
            raise ValueError(f'{path.name}: truncated PCM payload')
    return values.astype(np.float64) / 32768


def finite_number(value, name):
    if type(value) not in (int, float) or not np.isfinite(value):
        raise ValueError(f'{name} must be a finite number')
    return float(value)


def top_peaks(power_db, frequencies, min_distance):
    peaks, _ = find_peaks(power_db, distance=min_distance)
    if peaks.size < 2:
        raise ValueError('Spectrum must contain two distinct peaks')
    strongest = peaks[np.argsort(power_db[peaks])[-2:]]
    return frequencies[strongest]


def pair_errors(observed, expected):
    return np.abs(np.sort(observed) - np.sort(expected))


def score_s01(root, data, truth, manifest):
    nfft = truth['fft_size']
    rate, count = manifest['sample_rate_hz'], manifest['sample_count']
    frequencies = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    df = rate / nfft
    tones = np.asarray(truth['peak_frequencies_hz'])
    peaks = read_json(root / 'peaks.json')['peaks_hz']
    if not isinstance(peaks, list) or len(peaks) != 2:
        raise ValueError('peaks_hz must have exactly two entries')
    errors = pair_errors([finite_number(f, 'peaks_hz entry') for f in peaks], tones)

    with (root / 'spectrum.csv').open(encoding='utf-8') as stream:
        if stream.readline().strip() != 'frequency_hz,power_db':
            raise ValueError('spectrum.csv header must be frequency_hz,power_db')
        spectrum = np.loadtxt(stream, delimiter=',')
    if spectrum.shape != (nfft, 2) or not np.isfinite(spectrum).all():
        raise ValueError('Invalid spectrum shape or values')
    if not np.allclose(spectrum[:, 0], frequencies, atol=1e-3, rtol=0):
        raise ValueError('Invalid signed FFT frequency grid')
    if abs(np.max(spectrum[:, 1])) > 0.1:
        raise ValueError('spectrum.csv peak must be normalized to 0 dB')
    samples = read_iq(data / manifest['path'], count)
    reference = np.fft.fftshift(np.mean(np.abs(np.fft.fft(samples.reshape(-1, nfft) * np.hanning(nfft)))**2, axis=0))
    spectral_errors = pair_errors(top_peaks(spectrum[:, 1], frequencies, 3), top_peaks(reference, frequencies, 3))

    generated = read_iq(root / 'generated.cf32', count)
    phase = 2j * np.pi * np.arange(count) / rate
    basis = np.exp(phase[:, None] * tones)
    coefficients, *_ = np.linalg.lstsq(basis, generated, rcond=None)
    signal = basis @ coefficients
    measured_snr = 10 * np.log10(max(power(signal), 1e-30) / max(power(generated - signal), 1e-30))
    generated_power = np.fft.fftshift(np.mean(np.abs(np.fft.fft(generated.reshape(-1, nfft) * np.hanning(nfft)))**2, axis=0))
    generated_errors = pair_errors(top_peaks(generated_power, frequencies, 3), tones)
    return {
        'fft_bin_hz': df, 'peak_errors_hz': errors.tolist(), 'spectrum_peak_errors_hz': spectral_errors.tolist(),
        'generated_peak_errors_hz': generated_errors.tolist(), 'generated_snr_db': float(measured_snr),
        'passed': bool(max(errors.max(), spectral_errors.max(), generated_errors.max()) <= 2 * df
                       and abs(measured_snr - 20) <= 1),
    }


def score_s02(root, truth, *, prefix=''):
    metadata = read_json(root / f'{prefix}result.json')
    reported_rate = finite_number(metadata['sample_rate_hz'], 'sample_rate_hz')
    rate = truth['output_rate_hz']
    output = read_iq(root / f'{prefix}decimated.cf32', truth['output_sample_count'])
    if 'num_complex_samples' in metadata:
        count = metadata['num_complex_samples']
        if type(count) is not int or count != output.size:
            raise ValueError(f'num_complex_samples must match the CF32 file ({output.size})')
    steady = output[2048:-2048]
    steady = steady[:steady.size - steady.size % 5]
    phase = -2j * np.pi * np.arange(steady.size) / rate
    desired = abs(np.mean(steady * np.exp(phase * truth['desired_frequency_hz'])))
    interference = abs(np.mean(steady * np.exp(phase * truth['aliased_interference_hz'])))
    loss = -20 * np.log10(max(desired, 1e-15) / truth['input_amplitudes'][0])
    suppression = -20 * np.log10(max(interference, 1e-15) / truth['input_amplitudes'][1])
    return {'output_sample_rate_hz': reported_rate, 'output_samples': output.size,
            'desired_loss_db': float(loss), 'interference_suppression_db': float(suppression),
            'passed': bool(reported_rate == rate and loss <= 1 and suppression >= 30)}


def aligned_correlation(reference, output, margin):
    reference = reference[margin:-margin]
    reference -= reference.mean()
    if output.size < reference.size:
        raise ValueError('Demodulated audio does not cover the evaluation window')
    n = reference.size
    output = output[:n + 2 * margin]
    sums = np.r_[0, np.cumsum(output)]
    squares = np.r_[0, np.cumsum(output**2)]
    variance = squares[n:] - squares[:-n] - (sums[n:] - sums[:-n])**2 / n
    denominator = np.linalg.norm(reference) * np.sqrt(np.maximum(variance, 0))
    numerator = correlate(output, reference, mode='valid', method='fft')
    scores = np.divide(numerator, denominator, out=np.zeros_like(numerator), where=denominator > 0)
    position = int(np.argmax(scores))
    return float(np.clip(scores[position], -1, 1)), position - margin


def score_s03(root, data, truth):
    rate = truth['audio_rate_hz']
    reference = read_pcm16(data / 'S03.wav', rate)
    output = read_pcm16(root / 'S03.wav', rate)
    margin = rate // 10
    if abs(output.size - reference.size) > margin:
        raise ValueError('Demodulated duration differs by over 100 ms')
    correlation, delay = aligned_correlation(reference, output, margin)
    iq = read_iq(root / 'S03.cf32', truth['iq_samples'])
    fs = truth['iq_rate_hz']
    reported_rate = read_json(root / 'S03.json')['iq_sample_rate_hz']
    # Use one second of steady phase-increment samples, with integer tone cycles.
    baseband = iq[fs // 2:fs // 2 + fs + 1]
    discriminator = np.angle(baseband[1:] * np.conj(baseband[:-1])).astype(np.float64) * fs / (2 * np.pi)
    discriminator -= discriminator.mean()
    phase = -2j * np.pi * np.arange(fs) / fs
    rms = np.sqrt(np.mean(discriminator**2))
    tone_ratios = [float(2 * abs(np.mean(discriminator * np.exp(phase * frequency))) / max(rms, 1e-15))
                   for frequency in truth['tones_hz']]
    return {'wav_sample_rate_hz': rate, 'wav_frames': output.size,
            'iq_sample_rate_hz': reported_rate, 'correlation': correlation, 'alignment_samples': delay,
            'discriminator_tone_to_rms_ratios': tone_ratios,
            'passed': bool(reported_rate == fs and correlation >= 0.90 and min(tone_ratios) >= 0.05)}


def score_s04(root, truth):
    reported = read_json(root / 'S4.json')['clips']
    by_input = {clip['input']: clip['events'] for clip in reported}
    expected_names = {clip['input'] for clip in truth['clips']}
    if set(by_input) != expected_names or len(reported) != len(by_input):
        raise ValueError('S4.json must include each S04 input exactly once')
    matches = hits = unmatched = 0
    worst_start = worst_end = worst_center = worst_bandwidth = 0.0
    duration = truth['samples_per_clip'] / truth['sample_rate_hz']
    for clip in truth['clips']:
        events = clip['events']
        observed = by_input[clip['input']]
        for event in observed:
            fields = ('start_s', 'end_s', 'center_frequency_hz', 'occupied_bandwidth_hz')
            start, end, center, bw = (finite_number(event[field], field) for field in fields)
            if not 0 <= start < end <= duration or bw <= 0 or abs(center) > truth['sample_rate_hz'] / 2:
                raise ValueError(f"Invalid event in {clip['input']}")
        for window in clip['noise_windows']:
            if any(max(p['start_s'], window['start_s']) < min(p['end_s'], window['end_s']) for p in observed):
                hits += 1
        if not observed:
            continue
        overlap = np.zeros((len(events), len(observed)))
        for i, j in itertools.product(range(len(events)), range(len(observed))):
            actual, predicted = events[i], observed[j]
            start = max(actual['start_s'], predicted['start_s'])
            end = min(actual['end_s'], predicted['end_s'])
            union = max(actual['end_s'], predicted['end_s']) - min(actual['start_s'], predicted['start_s'])
            overlap[i, j] = max(0, end - start) / union
        assignment = linear_sum_assignment(np.where(overlap >= 0.5, 100 + overlap, 0), maximize=True)
        accepted = [(i, j) for i, j in zip(*assignment) if overlap[i, j] >= 0.5]
        matches += len(accepted)
        unmatched += len(observed) - len(accepted)
        for i, j in accepted:
            actual, predicted = events[i], observed[j]
            worst_start = max(worst_start, abs(actual['start_s'] - predicted['start_s']))
            worst_end = max(worst_end, abs(actual['end_s'] - predicted['end_s']))
            worst_center = max(worst_center, abs(actual['center_frequency_hz'] - predicted['center_frequency_hz']))
            bw = actual['occupied_bandwidth_hz']
            worst_bandwidth = max(worst_bandwidth, abs(predicted['occupied_bandwidth_hz'] - bw) / bw)
    detection = matches / truth['event_count']
    false_alarm = hits / truth['noise_window_count']
    return {'matched_events': matches, 'unmatched_predictions': unmatched,
            'detection_rate': detection, 'false_alarm_rate': false_alarm,
            'max_start_error_ms': 1000 * worst_start, 'max_end_error_ms': 1000 * worst_end,
            'max_center_error_hz': worst_center, 'max_obw_relative_error': worst_bandwidth,
            'passed': bool(detection >= 0.95 and false_alarm <= 0.05 and worst_start <= 0.020000001
                           and worst_end <= 0.020000001 and worst_center <= 1000 and worst_bandwidth <= 0.100000001)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task', choices=('S01', 'S02', 'S03', 'S04'))
    parser.add_argument('outputs', type=Path)
    parser.add_argument('--data-dir', type=Path, default=DATA)
    parser.add_argument('--s02-prefix', default='', help='Optional prefix shared by the two S02 output filenames')
    args = parser.parse_args()
    if args.s02_prefix and args.task != 'S02':
        parser.error('--s02-prefix requires task S02')
    try:
        truth = read_json(args.data_dir / 'truth.json')[args.task]
        if args.task == 'S01':
            manifest = next(entry for entry in read_json(args.data_dir / 'manifest.json')['files'] if entry['task'] == 'S01')
            result = score_s01(args.outputs, args.data_dir, truth, manifest)
        elif args.task == 'S02':
            result = score_s02(args.outputs, truth, prefix=args.s02_prefix)
        elif args.task == 'S03':
            result = score_s03(args.outputs, args.data_dir, truth)
        else:
            result = score_s04(args.outputs, truth)
    except (OSError, ValueError, KeyError, TypeError, wave.Error) as error:
        result = {'passed': False, 'error': str(error)}
    print(json.dumps({'task': args.task, **result}, ensure_ascii=False, indent=2, allow_nan=False))
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
