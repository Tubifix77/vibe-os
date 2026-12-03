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
        carry.extend_from_slice(&bytes[..count]);
        let complete_bytes = carry.len() / 4 * 4;
        let mut input = Vec::with_capacity(complete_bytes / 4);
        for sample_bytes in carry[..complete_bytes].chunks_exact(4) {
            input.push(f32::from_le_bytes([
                sample_bytes[0], sample_bytes[1], sample_bytes[2], sample_bytes[3],
            ]));
        }
        carry.drain(..complete_bytes);
        for sample in resampler.push(&input) {
            writer.write_all(&sample.to_le_bytes())?;
        }
        writer.flush()?;
    }

    if !carry.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "input ended with an incomplete f32 sample",
        ).into());
    }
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
