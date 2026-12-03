//! Small, dependency-free audio primitives for the VibeOS voice pipeline.
//!
//! The resampler is deliberately independent of microphone and model APIs.
//! It is designed for causal, fixed-latency streaming and can be tested on CI.

use std::collections::VecDeque;
use std::f64::consts::PI;

fn greatest_common_divisor(mut left: u32, mut right: u32) -> u32 {
    while right != 0 {
        let remainder = left % right;
        left = right;
        right = remainder;
    }
    left
}

/// Streaming windowed-sinc resampler. Input and output are mono f32 samples.
///
/// The implementation uses a symmetric low-pass FIR kernel and retains only
/// the history needed for the next output sample. Calls to push may use any
/// chunk size; output is invariant to chunk boundaries.
pub struct StreamingResampler {
    input_rate: u32,
    output_rate: u32,
    samples: VecDeque<f32>,
    base_index: i64,
    total_input: u64,
    next_center: u64,
    phase_remainder: u64,
    phase_index: usize,
    radius: i64,
    // Coefficients repeat with the rational resampling phase. Precomputing
    // them removes 65 window/sinc/trigonometric evaluations per output sample.
    kernel_phases: Vec<Vec<f64>>,
    finished: bool,
}

impl StreamingResampler {
    pub fn new(input_rate: u32, output_rate: u32) -> Result<Self, &'static str> {
        if !(8_000..=192_000).contains(&input_rate)
            || !(8_000..=192_000).contains(&output_rate)
        {
            return Err("sample rates must be between 8000 and 192000 Hz");
        }
        let ratio = output_rate as f64 / input_rate as f64;
        let radius = 32_i64;
        let cutoff = 0.45 * ratio.min(1.0);
        let phase_count = output_rate / greatest_common_divisor(input_rate, output_rate);
        // Keep precomputed kernels bounded for unusual, nearly-coprime rate
        // pairs. The application uses 16 kHz output (at most 16,000 phases).
        if phase_count > 16_384 {
            return Err("resampling ratio requires more than 16384 filter phases");
        }
        let mut kernel_phases = Vec::with_capacity(phase_count as usize);
        for phase in 0..phase_count {
            let remainder = (
                (phase as u128 * input_rate as u128) % output_rate as u128
            ) as f64 / output_rate as f64;
            let mut kernel = Vec::with_capacity((2 * radius + 1) as usize);
            let mut weight_sum = 0.0_f64;
            for index in -radius..=radius {
                let distance = index as f64 - remainder;
                let normalized = distance / radius as f64;
                let window = if normalized.abs() <= 1.0 {
                    0.42 + 0.5 * (PI * normalized).cos()
                        + 0.08 * (2.0 * PI * normalized).cos()
                } else { 0.0 };
                let argument = 2.0 * cutoff * distance;
                let sinc = if argument.abs() < 1.0e-12 {
                    1.0
                } else { (PI * argument).sin() / (PI * argument) };
                let weight = 2.0 * cutoff * sinc * window;
                kernel.push(weight);
                weight_sum += weight;
            }
            if weight_sum.abs() > 1.0e-12 {
                for weight in &mut kernel {
                    *weight /= weight_sum;
                }
            } else {
                kernel.fill(0.0);
            }
            kernel_phases.push(kernel);
        }
        Ok(Self {
            input_rate,
            output_rate,
            samples: VecDeque::new(),
            base_index: 0,
            total_input: 0,
            next_center: 0,
            phase_remainder: 0,
            phase_index: 0,
            radius,
            kernel_phases,
            finished: false,
        })
    }

    /// Append input samples and return all output samples currently available.
    pub fn push(&mut self, input: &[f32]) -> Vec<f32> {
        if self.finished || input.is_empty() {
            return Vec::new();
        }
        // A single corrupt/non-finite sample must not poison an entire stream.
        self.samples.extend(input.iter().copied().map(clean_sample));
        self.total_input += input.len() as u64;
        self.produce(None)
    }

    /// Finish the stream and return any remaining output samples.
    pub fn finish(&mut self) -> Vec<f32> {
        if self.finished {
            return Vec::new();
        }
        self.finished = true;
        let original_end = self.total_input;
        self.produce(Some(original_end))
    }

    pub fn input_rate(&self) -> u32 { self.input_rate }
    pub fn output_rate(&self) -> u32 { self.output_rate }

    #[inline]
    fn sample_at(&self, absolute_index: i64) -> f64 {
        if absolute_index < 0 { return 0.0; }
        let relative = absolute_index - self.base_index;
        if relative < 0 { return 0.0; }
        self.samples.get(relative as usize).copied().unwrap_or(0.0) as f64
    }

    fn produce(&mut self, final_limit: Option<u64>) -> Vec<f32> {
        let input_limit = final_limit.unwrap_or(self.total_input).min(self.total_input);
        let remaining_input = input_limit.saturating_sub(self.next_center);
        let estimated_output = (
            remaining_input as u128 * self.output_rate as u128
                + self.input_rate as u128 - 1
        ) / self.input_rate as u128;
        let capacity = usize::try_from(estimated_output).unwrap_or(0);
        let mut output = Vec::with_capacity(capacity);
        loop {
            let center = self.next_center as i64;
            let phase = self.phase_index;

            // Causal FIR: center the kernel radius samples behind the current
            // input position. The precomputed phase kernel keeps this suitable
            // for continuous real-time microphone frames on slower CPUs.
            if let Some(limit) = final_limit {
                if center as u64 >= limit { break; }
            }
            if center >= self.total_input as i64 { break; }
            let filter_start = center - 2 * self.radius;
            let kernel = &self.kernel_phases[phase];
            let mut value = 0.0_f64;
            for (offset, weight) in kernel.iter().enumerate() {
                value += self.sample_at(filter_start + offset as i64) * weight;
            }
            output.push(value.clamp(-1.0, 1.0) as f32);

            // Advance the rational input position using integer remainder
            // accumulation. This avoids a 128-bit multiply/divide per sample.
            let phase_accumulator = self.phase_remainder + self.input_rate as u64;
            self.next_center += phase_accumulator / self.output_rate as u64;
            self.phase_remainder = phase_accumulator % self.output_rate as u64;
            self.phase_index += 1;
            if self.phase_index == self.kernel_phases.len() {
                self.phase_index = 0;
            }
        }

        let keep_from = (self.next_center as i64 - 2 * self.radius - 1).max(0);
        while self.base_index < keep_from && !self.samples.is_empty() {
            self.samples.pop_front();
            self.base_index += 1;
        }
        output
    }
}

/// Basic level measurements for one mono frame.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct AudioLevel {
    pub peak: f32,
    pub rms: f32,
    pub is_speech: bool,
}

fn clean_sample(sample: f32) -> f32 {
    if sample.is_finite() { sample.clamp(-1.0, 1.0) } else { 0.0 }
}

pub fn measure_level(samples: &[f32], threshold: f32) -> AudioLevel {
    if samples.is_empty() {
        return AudioLevel { peak: 0.0, rms: 0.0, is_speech: false };
    }
    let mut peak = 0.0_f32;
    let mut sum_squares = 0.0_f64;
    for &sample in samples {
        let value = clean_sample(sample);
        peak = peak.max(value.abs());
        sum_squares += (value as f64) * (value as f64);
    }
    let rms = (sum_squares / samples.len() as f64).sqrt() as f32;
    // Invalid thresholds must never turn silence into speech (negative
    // thresholds) or silently produce an unpredictable comparison (NaN).
    let valid_threshold = threshold.is_finite() && threshold >= 0.0;
    AudioLevel {
        peak,
        rms,
        is_speech: valid_threshold && peak >= threshold,
    }
}

/// Fixed-size frame splitter. It never loses samples between arbitrary pushes.
pub struct FrameBuffer {
    frame_size: usize,
    pending: VecDeque<f32>,
}

impl FrameBuffer {
    pub fn new(frame_size: usize) -> Result<Self, &'static str> {
        if frame_size == 0 { return Err("frame size must be greater than zero"); }
        Ok(Self { frame_size, pending: VecDeque::new() })
    }

    pub fn push(&mut self, samples: &[f32]) -> Vec<Vec<f32>> {
        self.pending.extend(samples.iter().copied().map(clean_sample));
        let mut frames = Vec::new();
        while self.pending.len() >= self.frame_size {
            frames.push(self.pending.drain(..self.frame_size).collect());
        }
        frames
    }

    /// Drain the final incomplete frame without discarding its samples.
    pub fn take_pending(&mut self) -> Vec<f32> {
        self.pending.drain(..).collect()
    }

    pub fn pending_samples(&self) -> usize { self.pending.len() }
}

/// Streaming command segmenter matching the Python capture defaults.
///
/// Frames are mono float32 at the caller's chosen rate. The caller supplies
/// the frame size and timing limits in frames, so this primitive does not
/// depend on wall-clock timers or a particular microphone API.
pub struct SpeechSegmenter {
    frame_size: usize,
    pre_roll_limit: usize,
    silence_limit: usize,
    max_frames: usize,
    threshold: f32,
    pre_roll: VecDeque<Vec<f32>>,
    captured: Vec<f32>,
    started: bool,
    silent_frames: usize,
    frames_seen: usize,
    done: bool,
}

impl SpeechSegmenter {
    pub fn new(
        frame_size: usize,
        pre_roll_frames: usize,
        silence_limit_frames: usize,
        max_frames: usize,
        threshold: f32,
    ) -> Result<Self, &'static str> {
        if frame_size == 0 { return Err("frame size must be greater than zero"); }
        if silence_limit_frames == 0 { return Err("silence limit must be greater than zero"); }
        if max_frames == 0 { return Err("maximum frame count must be greater than zero"); }
        if !threshold.is_finite() || threshold < 0.0 {
            return Err("speech threshold must be a finite non-negative value");
        }
        Ok(Self {
            frame_size,
            pre_roll_limit: pre_roll_frames,
            silence_limit: silence_limit_frames,
            max_frames,
            threshold,
            pre_roll: VecDeque::new(),
            captured: Vec::new(),
            started: false,
            silent_frames: 0,
            frames_seen: 0,
            done: false,
        })
    }

    /// Feed one exact-size frame. Returns the complete segment when finished.
    pub fn push_frame(&mut self, frame: &[f32]) -> Result<Option<Vec<f32>>, &'static str> {
        if frame.len() != self.frame_size {
            return Err("frame length does not match configured frame size");
        }
        if self.done { return Ok(None); }
        self.frames_seen += 1;
        let speech = measure_level(frame, self.threshold).is_speech;

        if !self.started {
            if self.pre_roll_limit > 0 {
                if self.pre_roll.len() == self.pre_roll_limit {
                    self.pre_roll.pop_front();
                }
                self.pre_roll.push_back(frame.iter().copied().map(clean_sample).collect());
            }
            if speech {
                self.started = true;
                if self.pre_roll_limit == 0 {
                    self.captured.extend(frame.iter().copied().map(clean_sample));
                } else {
                    for buffered in self.pre_roll.drain(..) {
                        self.captured.extend(buffered);
                    }
                }
            } else if self.frames_seen >= self.max_frames {
                self.done = true;
                return Ok(Some(Vec::new()));
            }
        } else {
            self.captured.extend(frame.iter().copied().map(clean_sample));
            if speech {
                self.silent_frames = 0;
            } else {
                self.silent_frames += 1;
            }
        }

        if self.started
            && (self.silent_frames >= self.silence_limit
                || self.frames_seen >= self.max_frames)
        {
            self.done = true;
            return Ok(Some(std::mem::take(&mut self.captured)));
        }
        Ok(None)
    }

    /// End capture explicitly, returning the captured audio (or an empty segment).
    pub fn finish(&mut self) -> Option<Vec<f32>> {
        if self.done { return None; }
        self.done = true;
        if self.started {
            Some(std::mem::take(&mut self.captured))
        } else {
            Some(Vec::new())
        }
    }

    pub fn frames_seen(&self) -> usize { self.frames_seen }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sine_wave(rate: u32, hz: f64, seconds: f64) -> Vec<f32> {
        let count = (rate as f64 * seconds) as usize;
        (0..count)
            .map(|n| (2.0 * PI * hz * n as f64 / rate as f64).sin() as f32 * 0.7)
            .collect()
    }

    #[test]
    fn converts_44100_to_16000_with_expected_duration() {
        let input = sine_wave(44_100, 440.0, 1.0);
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut output = resampler.push(&input);
        output.extend(resampler.finish());
        assert!((output.len() as i64 - 16_000).abs() <= 1);
    }


    #[test]
    fn resampler_preserves_duration_across_supported_input_rates() {
        for rate in [8_000_u32, 16_000, 48_000, 96_000, 192_000] {
            let input_count = (rate / 4) as usize;
            let input = sine_wave(rate, 440.0, 0.25);
            assert_eq!(input.len(), input_count);
            let mut resampler = StreamingResampler::new(rate, 16_000).unwrap();
            let mut output = Vec::new();
            for chunk in input.chunks(113) {
                output.extend(resampler.push(chunk));
            }
            output.extend(resampler.finish());
            assert_eq!(output.len(), 4_000, "unexpected duration at {rate} Hz");
            assert!(output.iter().all(|sample| sample.is_finite()));
            assert_eq!(resampler.next_center, input_count as u64);
            assert_eq!(resampler.phase_remainder, 0);
            assert_eq!(resampler.phase_index, 0);
        }
    }

    #[test]
    fn precomputed_kernel_count_matches_rational_phase_period() {
        let cases = [(44_100, 160), (48_000, 1), (96_000, 1), (8_000, 2)];
        for (input_rate, expected_phases) in cases {
            let resampler = StreamingResampler::new(input_rate, 16_000).unwrap();
            assert_eq!(resampler.kernel_phases.len(), expected_phases);
            assert!(resampler.kernel_phases.iter().all(|phase| phase.len() == 65));
        }
    }

    #[test]
    fn resampler_runs_through_full_default_phase_cycle_without_panicking() {
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let input = vec![0.1_f32; 44_100];
        let output = resampler.push(&input);
        assert_eq!(output.len(), 16_000);
        assert!(output.iter().all(|sample| sample.is_finite()));
        assert!(resampler.kernel_phases.iter().all(|phase| phase.len() == 65));
        assert_eq!(resampler.next_center, 44_100);
        assert_eq!(resampler.phase_remainder, 0);
        assert_eq!(resampler.phase_index, 0);
    }

    #[test]
    fn precomputed_phase_coefficients_match_direct_windowed_sinc_formula() {
        let input_rate = 44_100_u32;
        let output_rate = 16_000_u32;
        let resampler = StreamingResampler::new(input_rate, output_rate).unwrap();
        let cutoff = 0.45 * output_rate as f64 / input_rate as f64;

        for phase in [0_usize, 1, 79, 159] {
            let remainder = (
                (phase as u128 * input_rate as u128) % output_rate as u128
            ) as f64 / output_rate as f64;
            let mut reference = Vec::new();
            let mut sum = 0.0_f64;
            for tap in -32_i64..=32 {
                let distance = tap as f64 - remainder;
                let normalized = distance / 32.0;
                let window = if normalized.abs() <= 1.0 {
                    0.42 + 0.5 * (PI * normalized).cos()
                        + 0.08 * (2.0 * PI * normalized).cos()
                } else {
                    0.0
                };
                let argument = 2.0 * cutoff * distance;
                let sinc = if argument.abs() < 1.0e-12 {
                    1.0
                } else {
                    (PI * argument).sin() / (PI * argument)
                };
                let weight = 2.0 * cutoff * sinc * window;
                reference.push(weight);
                sum += weight;
            }
            for (actual, raw) in resampler.kernel_phases[phase].iter().zip(reference) {
                assert!((actual - raw / sum).abs() < 1.0e-12);
            }
        }
    }

    #[test]
    fn one_hundred_ms_microphone_frame_produces_one_hundred_ms_at_16khz() {
        let input = sine_wave(44_100, 440.0, 0.1);
        assert_eq!(input.len(), 4_410);
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let output = resampler.push(&input);
        assert_eq!(output.len(), 1_600);
        assert_eq!(resampler.next_center, 4_410);
        assert_eq!(resampler.phase_remainder, 0);
        assert_eq!(resampler.phase_index, 0);
        // No finish call is needed to make a live microphone frame available.
    }

    #[test]
    fn chunk_boundaries_do_not_change_resampled_output() {
        let input = sine_wave(44_100, 997.0, 0.8);
        let mut whole = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut expected = whole.push(&input);
        expected.extend(whole.finish());
        let mut chunked = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut actual = Vec::new();
        for chunk in input.chunks(137) { actual.extend(chunked.push(chunk)); }
        actual.extend(chunked.finish());
        assert_eq!(actual.len(), expected.len());
        for (left, right) in actual.iter().zip(expected.iter()) {
            assert!((left - right).abs() < 1.0e-6);
        }
    }

    #[test]
    fn streaming_resampler_keeps_only_bounded_filter_history() {
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let silence = vec![0.0_f32; 4_410];
        for _ in 0..100 {
            let _ = resampler.push(&silence);
        }
        assert!(resampler.samples.len() <= 70);
    }

    #[test]
    fn causal_resampler_has_expected_fixed_input_delay() {
        let mut input = vec![0.0_f32; 300];
        input[0] = 1.0;
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut output = resampler.push(&input);
        output.extend(resampler.finish());

        let peak_index = output
            .iter()
            .enumerate()
            .max_by(|left, right| left.1.abs().total_cmp(&right.1.abs()))
            .map(|(index, _)| index)
            .unwrap();
        // 32 input samples at 44.1 kHz correspond to 11.6 output samples.
        assert_eq!(peak_index, 12);
    }

    #[test]
    fn preserves_dc_level_after_filter_settling() {
        let input = vec![0.25_f32; 44_100];
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut output = resampler.push(&input);
        output.extend(resampler.finish());
        assert!(output[100..].iter().all(|sample| (*sample - 0.25).abs() < 1.0e-4));
    }

    #[test]
    fn preserves_passband_sine_level() {
        let input = sine_wave(44_100, 1_000.0, 1.0);
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut output = resampler.push(&input);
        output.extend(resampler.finish());
        let measured = measure_level(&output[100..output.len() - 100], 0.02);
        assert!(measured.rms > 0.4 && measured.rms < 0.55);
        assert!(measured.is_speech);
    }

    #[test]
    fn attenuates_frequencies_above_output_nyquist() {
        let input = sine_wave(44_100, 12_000.0, 1.0);
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let mut output = resampler.push(&input);
        output.extend(resampler.finish());
        let measured = measure_level(&output[100..output.len() - 100], 0.02);
        assert!(measured.rms < 0.03, "unexpected alias energy: {}", measured.rms);
    }

    #[test]
    fn invalid_level_thresholds_never_report_speech() {
        let samples = [0.0_f32, 0.0, 0.0];
        assert!(!measure_level(&samples, f32::NAN).is_speech);
        assert!(!measure_level(&samples, f32::INFINITY).is_speech);
        assert!(!measure_level(&samples, -0.01).is_speech);
        assert!(measure_level(&samples, 0.0).is_speech);
    }

    #[test]
    fn frame_buffer_handles_irregular_chunks_without_dropping_samples() {
        let mut buffer = FrameBuffer::new(4).unwrap();
        assert_eq!(buffer.push(&[0.1, 0.2, 0.3]), Vec::<Vec<f32>>::new());
        assert_eq!(buffer.pending_samples(), 3);
        assert_eq!(
            buffer.push(&[0.4, 0.5, 0.6, 0.7, 0.8]),
            vec![vec![0.1, 0.2, 0.3, 0.4], vec![0.5, 0.6, 0.7, 0.8]]
        );
        assert_eq!(buffer.pending_samples(), 0);
    }

    #[test]
    fn frame_buffer_can_drain_final_incomplete_frame() {
        let mut buffer = FrameBuffer::new(4).unwrap();
        assert_eq!(
            buffer.push(&[0.1, 0.2, 0.3, 0.4, 0.5, 0.6]),
            vec![vec![0.1, 0.2, 0.3, 0.4]]
        );
        assert_eq!(buffer.pending_samples(), 2);
        assert_eq!(buffer.take_pending(), vec![0.5, 0.6]);
        assert_eq!(buffer.pending_samples(), 0);
        assert!(buffer.take_pending().is_empty());
    }

    #[test]
    fn frame_buffer_sanitizes_non_finite_and_out_of_range_samples() {
        let mut buffer = FrameBuffer::new(5).unwrap();
        let frames = buffer.push(&[f32::NAN, f32::INFINITY, f32::NEG_INFINITY, 2.0, -2.0]);
        assert_eq!(frames.len(), 1);
        assert_eq!(frames[0], vec![0.0, 1.0, -1.0, 1.0, -1.0]);
    }

    #[test]
    fn measures_peak_rms_and_speech_gate() {
        let level = measure_level(&[0.1, -0.2, 0.1, -0.2], 0.15);
        assert!((level.peak - 0.2).abs() < 1.0e-6);
        assert!((level.rms - 0.158_113_88).abs() < 1.0e-6);
        assert!(level.is_speech);
        assert!(!measure_level(&[0.01, -0.01], 0.02).is_speech);
        assert!(!measure_level(&[], 0.02).is_speech);
    }

    #[test]
    fn rejects_invalid_sample_rates_and_frame_sizes() {
        assert!(StreamingResampler::new(0, 16_000).is_err());
        assert!(StreamingResampler::new(44_100, 0).is_err());
        assert!(StreamingResampler::new(191_999, 192_000).is_err());
        assert!(FrameBuffer::new(0).is_err());
        assert!(SpeechSegmenter::new(0, 3, 15, 150, 0.02).is_err());
        assert!(SpeechSegmenter::new(1600, 3, 0, 150, 0.02).is_err());
    }

    #[test]
    fn speech_segmenter_keeps_preroll_and_trailing_silence() {
        let mut segmenter = SpeechSegmenter::new(2, 2, 2, 10, 0.02).unwrap();
        assert!(segmenter.push_frame(&[0.0, 0.0]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.1, 0.1]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.1, 0.1]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.0, 0.0]).unwrap().is_none());
        let captured = segmenter.push_frame(&[0.0, 0.0]).unwrap().unwrap();
        assert_eq!(captured.len(), 10);
        assert_eq!(&captured[0..2], &[0.0_f32, 0.0_f32]);
        assert_eq!(&captured[2..6], &[0.1_f32, 0.1_f32, 0.1_f32, 0.1_f32]);
        assert_eq!(&captured[6..10], &[0.0_f32, 0.0_f32, 0.0_f32, 0.0_f32]);
        assert!(segmenter.finish().is_none());
    }

    #[test]
    fn speech_segmenter_retains_only_the_latest_preroll_frames() {
        let mut segmenter = SpeechSegmenter::new(1, 2, 1, 10, 0.02).unwrap();
        assert!(segmenter.push_frame(&[0.001]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.002]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.003]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.1]).unwrap().is_none());
        let captured = segmenter.push_frame(&[0.0]).unwrap().unwrap();
        assert_eq!(captured, vec![0.002, 0.003, 0.1, 0.0]);
    }

    #[test]
    fn speech_segmenter_captures_first_frame_when_preroll_is_disabled() {
        let mut segmenter = SpeechSegmenter::new(2, 0, 1, 3, 0.02).unwrap();
        let captured = segmenter.push_frame(&[0.1, 0.1]).unwrap();
        assert!(captured.is_none());
        let captured = segmenter.push_frame(&[0.0, 0.0]).unwrap().unwrap();
        assert_eq!(captured, vec![0.1, 0.1, 0.0, 0.0]);
    }

    #[test]
    fn speech_segmenter_returns_empty_when_no_speech_arrives() {
        let mut segmenter = SpeechSegmenter::new(2, 2, 2, 3, 0.02).unwrap();
        assert!(segmenter.push_frame(&[0.0, 0.0]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.0, 0.0]).unwrap().is_none());
        assert_eq!(segmenter.push_frame(&[0.0, 0.0]).unwrap(), Some(Vec::new()));
    }

    #[test]
    fn speech_segmenter_enforces_maximum_capture_duration() {
        let mut segmenter = SpeechSegmenter::new(2, 1, 10, 3, 0.02).unwrap();
        assert!(segmenter.push_frame(&[0.1, 0.1]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.1, 0.1]).unwrap().is_none());
        let captured = segmenter.push_frame(&[0.1, 0.1]).unwrap().unwrap();
        assert_eq!(captured.len(), 6);
        assert_eq!(segmenter.frames_seen(), 3);
    }

    #[test]
    fn non_finite_audio_samples_are_treated_as_silence() {
        let level = measure_level(&[f32::NAN, f32::INFINITY, f32::NEG_INFINITY], 0.02);
        assert_eq!(level, AudioLevel { peak: 0.0, rms: 0.0, is_speech: false });

        let clipped = measure_level(&[2.0, -2.0], 0.5);
        assert_eq!(clipped, AudioLevel { peak: 1.0, rms: 1.0, is_speech: true });

        let mut resampler = StreamingResampler::new(16_000, 16_000).unwrap();
        let output = resampler.push(&[f32::NAN, f32::INFINITY, f32::NEG_INFINITY, 2.0, -2.0, 0.25]);
        assert!(output.iter().all(|sample| sample.is_finite()));
        assert!(output.iter().all(|sample| sample.abs() <= 1.0));
    }

    #[test]
    fn segmenter_sanitizes_corrupt_samples_in_captured_audio() {
        let mut segmenter = SpeechSegmenter::new(2, 1, 1, 4, 0.02).unwrap();
        assert!(segmenter.push_frame(&[f32::NAN, f32::INFINITY]).unwrap().is_none());
        assert!(segmenter.push_frame(&[0.1, 0.1]).unwrap().is_none());
        let captured = segmenter.push_frame(&[0.0, 0.0]).unwrap().unwrap();
        assert_eq!(captured, vec![0.0, 0.0, 0.1, 0.1, 0.0, 0.0]);
    }

    #[test]
    fn resampler_finish_is_terminal_and_idempotent() {
        let input = sine_wave(44_100, 440.0, 0.1);
        let mut resampler = StreamingResampler::new(44_100, 16_000).unwrap();
        let first = resampler.push(&input);
        assert_eq!(first.len(), 1_600);
        assert!(resampler.finish().is_empty());
        assert!(resampler.finish().is_empty());
        assert!(resampler.push(&input).is_empty());
    }

    #[test]
    fn speech_segmenter_rejects_invalid_thresholds() {
        assert!(SpeechSegmenter::new(1600, 3, 15, 150, f32::NAN).is_err());
        assert!(SpeechSegmenter::new(1600, 3, 15, 150, f32::INFINITY).is_err());
        assert!(SpeechSegmenter::new(1600, 3, 15, 150, -0.01).is_err());
    }

    #[test]
    fn speech_segmenter_rejects_wrong_frame_lengths() {
        let mut segmenter = SpeechSegmenter::new(2, 1, 2, 10, 0.02).unwrap();
        assert!(segmenter.push_frame(&[0.0]).is_err());
    }
}
