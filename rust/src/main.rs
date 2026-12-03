use std::env;
use std::io::{self, Read, Write};
use vibeos_audio::StreamingResampler;

fn parse_input_rate() -> Result<u32, String> {
    let mut args = env::args().skip(1);
    match args.next().as_deref() {
        None => Ok(44_100),
        Some("--input-rate") => {
            let value = args.next().ok_or_else(|| "missing value after --input-rate".to_string())?;
            if args.next().is_some() { return Err("unexpected extra argument".to_string()); }
            value.parse::<u32>().map_err(|_| "input rate must be an integer".to_string())
        }
        Some(other) => Err(format!("unknown argument: {other}")),
    }
}

/// Decode complete little-endian f32 values while retaining a fragmented tail.
fn decode_samples(carry: &mut Vec<u8>, bytes: &[u8]) -> Vec<f32> {
    carry.extend_from_slice(bytes);
    let complete_bytes = carry.len() / 4 * 4;
    let samples = carry[..complete_bytes]
        .chunks_exact(4)
        .map(|sample_bytes| {
            f32::from_le_bytes([
                sample_bytes[0],
                sample_bytes[1],
                sample_bytes[2],
                sample_bytes[3],
            ])
        })
        .collect();
    carry.drain(..complete_bytes);
    samples
}

fn validate_complete_input(carry: &[u8]) -> io::Result<()> {
    if carry.is_empty() {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "input ended with an incomplete f32 sample",
        ))
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let input_rate = parse_input_rate().map_err(|message| {
        io::Error::new(io::ErrorKind::InvalidInput, message)
    })?;
    let mut resampler = StreamingResampler::new(input_rate, 16_000)
        .map_err(|message| io::Error::new(io::ErrorKind::InvalidInput, message))?;

    // Binary protocol: little-endian mono f32 samples in and out. Diagnostics
    // are intentionally sent to stderr so stdout remains pipe-safe.
    let stdin = io::stdin();
    let mut reader = stdin.lock();
    let stdout = io::stdout();
    let mut writer = io::BufWriter::new(stdout.lock());
    let mut bytes = [0_u8; 16 * 1024];
    let mut carry = Vec::with_capacity(3);

    loop {
        let count = reader.read(&mut bytes)?;
        if count == 0 { break; }
        let input = decode_samples(&mut carry, &bytes[..count]);
        for sample in resampler.push(&input) {
            writer.write_all(&sample.to_le_bytes())?;
        }
        writer.flush()?;
    }

    validate_complete_input(&carry)?;
    for sample in resampler.finish() {
        writer.write_all(&sample.to_le_bytes())?;
    }
    writer.flush()?;
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("vibeos-audio: {error}");
        std::process::exit(2);
    }
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_little_endian_samples_across_fragmented_reads() {
        let expected = [0.25_f32, -0.5_f32];
        let mut bytes = Vec::new();
        for sample in expected {
            bytes.extend_from_slice(&sample.to_le_bytes());
        }

        let mut carry = Vec::new();
        assert!(decode_samples(&mut carry, &bytes[..3]).is_empty());
        assert_eq!(carry.len(), 3);

        let decoded = decode_samples(&mut carry, &bytes[3..]);
        assert_eq!(decoded, expected.to_vec());
        assert!(carry.is_empty());
        assert!(validate_complete_input(&carry).is_ok());
    }

    #[test]
    fn rejects_incomplete_float_at_end_of_input() {
        let mut carry = Vec::new();
        assert!(decode_samples(&mut carry, &[0x00, 0x00, 0x80]).is_empty());
        let error = validate_complete_input(&carry).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert!(error.to_string().contains("incomplete f32 sample"));
    }
}
