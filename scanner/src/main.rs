//! ldr-scanner — performance-critical scanning core.
//!
//! Phase 4: the `carve` subcommand streams NDJSON on stdout — one JSON
//! object per line — so the Python UI can read results while the scan
//! is still running:
//!
//!   {"type":"progress","offset":N,"total":T,"rate_bytes_per_sec":R,"eta_seconds":E}
//!   {"type":"checkpoint","offset":N}          (every 1 MiB, resume point)
//!   {"type":"file","offset":N,"size":M,"format":"jpg","ext":"jpg",
//!    "confidence":"high","method":"footer"}
//!   {"type":"done","files_found":N,"bytes_scanned":M}
//!   {"type":"error","message":"..."}
//!
//! The scanner only reads the source (O_RDONLY via File::open) and
//! never writes to it. Pause/resume is the caller's job: it stops the
//! process and restarts it with `--start` at the last checkpoint offset.
//! Found files are identified by byte offset, so a resumed scan cannot
//! produce duplicates.

mod carver;
mod signatures;

use std::env;
use std::io::Write;
use std::process::ExitCode;
use std::time::Instant;

use carver::{scan, Carver};
use signatures::MAX_FILE_SIZE_DEFAULT;

const VERSION: &str = env!("CARGO_PKG_VERSION");
// Resume points are cheap (one small JSON line), so emit them often:
// pausing then loses at most 1 MiB of progress.
const CHECKPOINT_EVERY: u64 = 1024 * 1024;

fn print_help() {
    println!("ldr-scanner {VERSION}");
    println!("Performance-critical scanning core for Linux Data Recovery Professional.");
    println!();
    println!("USAGE:");
    println!("    ldr-scanner --version");
    println!("    ldr-scanner --help");
    println!("    ldr-scanner carve --source <path> [--start <offset>] [--end <offset>]");
    println!("                      [--formats jpg,png,...] [--max-file-size <bytes>]");
    println!();
    println!("`carve` scans the source sector by sector for known file");
    println!("signatures and streams NDJSON results on stdout. It only");
    println!("reads the source; it never writes to it.");
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

fn emit(line: &str) {
    println!("{line}");
    let _ = std::io::stdout().flush();
}

fn run_carve(args: &[String]) -> ExitCode {
    let mut source: Option<String> = None;
    let mut start: u64 = 0;
    let mut end: Option<u64> = None;
    let mut formats: Vec<String> = Vec::new();
    let mut max_file_size: u64 = MAX_FILE_SIZE_DEFAULT;
    let mut i = 0;
    while i < args.len() {
        let arg = &args[i];
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            args.get(*i).cloned()
        };
        match arg.as_str() {
            "--source" => source = take(&mut i),
            "--start" => start = take(&mut i).and_then(|v| v.parse().ok()).unwrap_or(0),
            "--end" => end = take(&mut i).and_then(|v| v.parse().ok()),
            "--formats" => {
                formats = take(&mut i)
                    .map(|v| v.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect())
                    .unwrap_or_default()
            }
            "--max-file-size" => {
                max_file_size = take(&mut i).and_then(|v| v.parse().ok()).unwrap_or(MAX_FILE_SIZE_DEFAULT)
            }
            other => {
                emit(&format!(
                    "{{\"type\":\"error\",\"message\":\"unrecognised carve option '{}'\"}}",
                    json_escape(other)
                ));
                return ExitCode::from(2);
            }
        }
        i += 1;
    }
    let Some(source) = source else {
        emit("{\"type\":\"error\",\"message\":\"--source is required\"}");
        return ExitCode::from(2);
    };

    let carver = Carver { max_file_size, formats, cap_size: carver::CAP_SIZE };
    let started = Instant::now();
    let mut last_progress = Instant::now();
    let mut last_checkpoint: u64 = start;
    let mut last_offset: u64 = start;
    let mut last_total: u64 = 0;

    let result = scan(
        &source,
        start,
        end,
        &carver,
        |f| {
            emit(&format!(
                "{{\"type\":\"file\",\"offset\":{},\"size\":{},\"format\":\"{}\",\"ext\":\"{}\",\"confidence\":\"{}\",\"method\":\"{}\"}}",
                f.offset,
                f.size,
                f.format.id,
                f.format.ext,
                f.confidence.as_str(),
                f.method
            ));
        },
        |offset, total| {
            last_offset = offset;
            last_total = total;
            if offset - last_checkpoint >= CHECKPOINT_EVERY {
                last_checkpoint = offset;
                emit(&format!("{{\"type\":\"checkpoint\",\"offset\":{offset}}}"));
            }
            if last_progress.elapsed().as_millis() >= 500 {
                last_progress = Instant::now();
                let elapsed = started.elapsed().as_secs_f64().max(0.001);
                let scanned = offset.saturating_sub(start) as f64;
                let rate = scanned / elapsed;
                let eta = if rate > 0.0 && total > offset {
                    ((total - offset) as f64 / rate) as u64
                } else {
                    0
                };
                emit(&format!(
                    "{{\"type\":\"progress\",\"offset\":{offset},\"total\":{total},\"rate_bytes_per_sec\":{},\"eta_seconds\":{eta}}}",
                    rate as u64
                ));
            }
        },
    );

    match result {
        Ok(found) => {
            emit(&format!(
                "{{\"type\":\"checkpoint\",\"offset\":{last_offset}}}",
            ));
            emit(&format!(
                "{{\"type\":\"done\",\"files_found\":{found},\"bytes_scanned\":{}}}",
                last_offset.saturating_sub(start)
            ));
            let _ = last_total;
            ExitCode::SUCCESS
        }
        Err(e) => {
            emit(&format!(
                "{{\"type\":\"error\",\"message\":\"{}\"}}",
                json_escape(&e.to_string())
            ));
            ExitCode::from(1)
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("--version") | Some("-V") => {
            println!("ldr-scanner {VERSION}");
            ExitCode::SUCCESS
        }
        Some("--help") | Some("-h") | None => {
            print_help();
            ExitCode::SUCCESS
        }
        Some("carve") => run_carve(&args[1..]),
        Some("scan") => {
            eprintln!("ldr-scanner: `scan` (quick scan) lives in the Python core (TSK fls/icat).");
            eprintln!("Use `carve` for the deep scan, or `ldr-scanner --help`.");
            ExitCode::from(2)
        }
        Some(other) => {
            eprintln!("ldr-scanner: unrecognised argument '{other}'.");
            eprintln!("Run `ldr-scanner --help` for the supported options.");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn version_is_set() {
        assert!(!super::VERSION.is_empty());
    }

    #[test]
    fn json_escape_handles_quotes() {
        assert_eq!(super::json_escape("a\"b\\c"), "a\\\"b\\\\c");
    }
}
