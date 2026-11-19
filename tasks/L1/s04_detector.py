"""GNU Radio Embedded Python Block for the ten independent S04 file chains."""

import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from gnuradio import gr


class blk(gr.sync_block):
    def __init__(
        self, clip_index=0, sample_rate=1e6, fft_size=1024, hop_size=256,
        threshold_db=6.0, merge_gap_frames=8, min_duration_frames=4,
        guard_frames=2, band_mask_db=3.0, bw_percentile=0.99,
        clip0_path="", clip1_path="", clip2_path="", clip3_path="",
        clip4_path="", clip5_path="", clip6_path="", clip7_path="",
        clip8_path="", clip9_path="", summary_path="",
    ):
        gr.sync_block.__init__(self, name="s4_burst", in_sig=[np.complex64],
                               out_sig=[np.complex64])
        paths = [clip0_path, clip1_path, clip2_path, clip3_path, clip4_path,
                 clip5_path, clip6_path, clip7_path, clip8_path, clip9_path]
        self.inputs = [Path(path).name for path in paths if path]
        self.clip_path = Path(paths[int(clip_index)])
        self.input_name = self.clip_path.name
        self.summary = Path(summary_path)
        if not self.input_name or len(set(self.inputs)) != len(self.inputs):
            raise ValueError("S04 requires distinct clip names")
        self.rate = float(sample_rate)
        self.nfft = int(fft_size)
        self.hop = int(hop_size)
        self.threshold = 10 ** (float(threshold_db) / 10)
        self.gap = int(merge_gap_frames)
        self.minimum = int(min_duration_frames)
        self.guard = int(guard_frames)
        self.mask = 10 ** (float(band_mask_db) / 10)
        self.percentile = float(bw_percentile)
        self.window = np.hanning(self.nfft)
        self.frequencies = np.fft.fftshift(np.fft.fftfreq(self.nfft, 1 / self.rate))

    def start(self):
        if self.summary.resolve() == self.clip_path.resolve():
            raise ValueError("S04 requires a separate summary")
        size = self.clip_path.stat().st_size
        if not size or size % 8:
            raise ValueError(f"Invalid CF32 file length: {self.clip_path}")
        self.sample_count = size // 8
        self.samples = np.empty(self.sample_count, dtype=np.complex64)
        self.delivered = 0
        self.published = False
        return True

    def work(self, input_items, output_items):
        source, output = input_items[0], output_items[0]
        count = min(len(source), len(output))
        end = self.delivered + count
        self.samples[self.delivered:end] = source[:count]
        output[:count] = source[:count]
        self.delivered = end
        return count

    def stop(self):
        if self.delivered != self.sample_count:
            raise RuntimeError(f"{self.input_name}: received {self.delivered} of {self.sample_count} samples")
        if not self.published:
            events = self.detect(self.samples)
            self.publish(events)
            self.published = True
            self.samples = None
        return True

    def publish(self, events):
        # GRC imports each Embedded Python Block as a separate module. The lock
        # file stays in place so every instance locks the same inode.
        with self.summary.with_suffix(self.summary.suffix + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                previous = json.loads(self.summary.read_text(encoding="utf-8"))
            except FileNotFoundError:
                previous = {"clips": []}
            records = {clip["input"]: clip["events"] for clip in previous["clips"]}
            if len(records) != len(previous["clips"]) or set(records) - set(self.inputs):
                raise ValueError("S04 summary contains unexpected or repeated inputs")
            if self.input_name in records and records[self.input_name] != events:
                raise ValueError(f"Conflicting detections for {self.input_name}")
            records[self.input_name] = events
            clips = [{"input": name, "events": records[name]} for name in self.inputs if name in records]
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.summary.parent,
                                    prefix=".s04-", delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    json.dump({"clips": clips}, stream, indent=2)
                    stream.close()
                    os.replace(temporary, self.summary)
                finally:
                    temporary.unlink(missing_ok=True)

    def spectrum(self, frames):
        values = np.fft.fft(frames * self.window, axis=1)
        return np.fft.fftshift((np.abs(values) ** 2).mean(axis=0))

    def detect(self, samples):
        frame_count = len(samples) // self.hop
        if len(samples) < self.nfft or frame_count == 0:
            return []
        frames = samples[:frame_count * self.hop].reshape(-1, self.hop)
        energy = np.einsum("ij,ij->i", frames.real, frames.real)
        energy += np.einsum("ij,ij->i", frames.imag, frames.imag)
        noise_energy = np.percentile(energy, 20)
        active = np.flatnonzero(energy > noise_energy * self.threshold)
        if not active.size:
            return []

        # Estimate the spectrum from quiet windows away from burst edges.
        strides = np.lib.stride_tricks.sliding_window_view(samples, self.nfft)[::self.hop]
        quiet = np.convolve(energy <= noise_energy * 1.5,
                            np.ones((self.nfft + self.hop - 1) // self.hop, dtype=int), "valid")
        candidates = np.flatnonzero(quiet == (self.nfft + self.hop - 1) // self.hop)
        candidates = candidates[candidates < len(strides)]
        if candidates.size > 512:
            candidates = candidates[np.linspace(0, candidates.size - 1, 512, dtype=int)]
        floor = self.spectrum(strides[candidates]) if candidates.size else np.zeros(self.nfft)

        events = []
        tail = (1 - self.percentile) / 2
        for interval in np.split(active, np.flatnonzero(np.diff(active) > self.gap + 1) + 1):
            if len(interval) < self.minimum:
                continue
            start, end = int(interval[0]), int(interval[-1]) + 1
            frames = strides[start:max(start + 1, end - (self.nfft - 1) // self.hop)]
            if not frames.size:
                continue
            signal = self.spectrum(frames)
            corrected = np.where(signal > floor * self.mask, np.maximum(signal - floor, 0), 0)
            total = corrected.sum()
            if total <= 0:
                continue
            df = self.rate / self.nfft
            cumulative = np.cumsum(corrected) / total
            left, right = np.interp([tail, 1 - tail], np.r_[0, cumulative],
                                    np.r_[self.frequencies[0] - df / 2, self.frequencies + df / 2])
            events.append({
                "start_s": round(max(0, start - self.guard) * self.hop / self.rate, 6),
                "end_s": round(min(len(samples), (end + self.guard) * self.hop) / self.rate, 6),
                "center_frequency_hz": round(float(corrected @ self.frequencies / total), 3),
                "occupied_bandwidth_hz": round(float(right - left), 3),
            })
        return events
