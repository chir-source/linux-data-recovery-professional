//! File signatures and per-format size determination.
//!
//! Each format knows how its total size is found, and how much that
//! method can be trusted:
//! - `HeaderSize` — the size is a field in the header (WAV, BMP, AVI, 7z).
//!   High confidence.
//! - `Footer` — search forward for an end marker (JPEG, GIF, PDF).
//!   High confidence when the marker is found.
//! - `Structure` — walk the format's own structure (PNG chunks, MP4 boxes,
//!   ZIP central directory, TIFF IFD, MP3 frames). High/medium confidence.
//! - `Cap` — no reliable end exists in the format (FLAC audio, MKV, RAR,
//!   old DOC, TIFF when the IFD walk fails). Size is the next known
//!   signature or a cap, whichever comes first. Low confidence, and the
//!   file is reported as 'partially recoverable' territory — the UI says so.

use std::os::unix::fs::FileExt;

pub const MAX_FILE_SIZE_DEFAULT: u64 = 512 * 1024 * 1024;
pub const SCAN_CHUNK: usize = 1024 * 1024;
pub const OVERLAP: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SizeMethod {
    HeaderSize,
    Footer,
    Structure,
    Cap,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Confidence {
    High,
    Medium,
    Low,
}

impl Confidence {
    pub fn as_str(&self) -> &'static str {
        match self {
            Confidence::High => "high",
            Confidence::Medium => "medium",
            Confidence::Low => "low",
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct Format {
    pub id: &'static str,
    pub ext: &'static str,
    pub magic: &'static [u8],
    /// Offset of the magic within the file (usually 0; MP4's ftyp is at 4).
    pub magic_offset: usize,
    pub method: SizeMethod,
}

pub const FORMATS: &[Format] = &[
    Format { id: "jpg", ext: "jpg", magic: b"\xFF\xD8\xFF", magic_offset: 0, method: SizeMethod::Footer },
    Format { id: "png", ext: "png", magic: b"\x89PNG\r\n\x1A\n", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "gif", ext: "gif", magic: b"GIF87a", magic_offset: 0, method: SizeMethod::Footer },
    Format { id: "gif", ext: "gif", magic: b"GIF89a", magic_offset: 0, method: SizeMethod::Footer },
    Format { id: "bmp", ext: "bmp", magic: b"BM", magic_offset: 0, method: SizeMethod::HeaderSize },
    Format { id: "tiff", ext: "tiff", magic: b"II*\x00", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "tiff", ext: "tiff", magic: b"MM\x00*", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "cr2", ext: "cr2", magic: b"II*\x00\x10\x00\x00\x00CR2", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "mp4", ext: "mp4", magic: b"ftyp", magic_offset: 4, method: SizeMethod::Structure },
    Format { id: "mp3", ext: "mp3", magic: b"ID3", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "mp3", ext: "mp3", magic: b"\xFF\xFB", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "mp3", ext: "mp3", magic: b"\xFF\xF3", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "mp3", ext: "mp3", magic: b"\xFF\xF2", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "wav", ext: "wav", magic: b"RIFF", magic_offset: 0, method: SizeMethod::HeaderSize },
    Format { id: "avi", ext: "avi", magic: b"RIFF", magic_offset: 0, method: SizeMethod::HeaderSize },
    Format { id: "flac", ext: "flac", magic: b"fLaC", magic_offset: 0, method: SizeMethod::Cap },
    Format { id: "pdf", ext: "pdf", magic: b"%PDF-", magic_offset: 0, method: SizeMethod::Footer },
    Format { id: "zip", ext: "zip", magic: b"PK\x03\x04", magic_offset: 0, method: SizeMethod::Structure },
    Format { id: "rar", ext: "rar", magic: b"Rar!\x1A\x07\x00", magic_offset: 0, method: SizeMethod::Cap },
    Format { id: "rar", ext: "rar", magic: b"Rar!\x1A\x07\x01\x00", magic_offset: 0, method: SizeMethod::Cap },
    Format { id: "7z", ext: "7z", magic: b"7z\xBC\xAF\x27\x1C", magic_offset: 0, method: SizeMethod::HeaderSize },
    Format { id: "doc", ext: "doc", magic: b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1", magic_offset: 0, method: SizeMethod::Cap },
    Format { id: "mkv", ext: "mkv", magic: b"\x1A\x45\xDF\xA3", magic_offset: 0, method: SizeMethod::Cap },
];

/// Identify a format from bytes at a candidate offset.
/// Returns the format whose magic matches at its magic_offset.
/// MP4/MOV/AVI/WAV need a second look at bytes 8..12 (see `refine`).
///
/// Dispatches on the first byte, so most positions cost one match
/// instead of comparing all 24 magics. The check order inside each
/// arm follows the FORMATS table order, so priorities are unchanged
/// (e.g. RIFF reports "wav" and `refine` later splits wav/avi; a CR2
/// still reports "tiff", as before). The MP4 arm keys on 0x00 because
/// a real file starts with a small ftyp box whose 4-byte big-endian
/// size has a zero high byte.
pub fn identify_at(buf: &[u8]) -> Option<Format> {
    fn at(buf: &[u8], off: usize, magic: &[u8]) -> bool {
        buf.len() >= off + magic.len() && &buf[off..off + magic.len()] == magic
    }
    let b0 = *buf.first()?;
    match b0 {
        0xFF => {
            if at(buf, 0, b"\xFF\xD8\xFF") {
                return Some(Format { id: "jpg", ext: "jpg", magic: b"\xFF\xD8\xFF", magic_offset: 0, method: SizeMethod::Footer });
            }
            if at(buf, 0, b"\xFF\xFB") || at(buf, 0, b"\xFF\xF3") || at(buf, 0, b"\xFF\xF2") {
                return Some(Format { id: "mp3", ext: "mp3", magic: b"\xFF\xFB", magic_offset: 0, method: SizeMethod::Structure });
            }
            None
        }
        0x89 => at(buf, 0, b"\x89PNG\r\n\x1A\n").then_some(Format { id: "png", ext: "png", magic: b"\x89PNG\r\n\x1A\n", magic_offset: 0, method: SizeMethod::Structure }),
        b'G' => {
            if at(buf, 0, b"GIF87a") || at(buf, 0, b"GIF89a") {
                return Some(Format { id: "gif", ext: "gif", magic: b"GIF87a", magic_offset: 0, method: SizeMethod::Footer });
            }
            None
        }
        b'B' => at(buf, 0, b"BM").then_some(Format { id: "bmp", ext: "bmp", magic: b"BM", magic_offset: 0, method: SizeMethod::HeaderSize }),
        b'I' => {
            if at(buf, 0, b"II*\x00") {
                return Some(Format { id: "tiff", ext: "tiff", magic: b"II*\x00", magic_offset: 0, method: SizeMethod::Structure });
            }
            if at(buf, 0, b"ID3") {
                return Some(Format { id: "mp3", ext: "mp3", magic: b"ID3", magic_offset: 0, method: SizeMethod::Structure });
            }
            None
        }
        b'M' => at(buf, 0, b"MM\x00*").then_some(Format { id: "tiff", ext: "tiff", magic: b"MM\x00*", magic_offset: 0, method: SizeMethod::Structure }),
        0x00 => at(buf, 4, b"ftyp").then_some(Format { id: "mp4", ext: "mp4", magic: b"ftyp", magic_offset: 4, method: SizeMethod::Structure }),
        b'R' => {
            if at(buf, 0, b"RIFF") {
                return Some(Format { id: "wav", ext: "wav", magic: b"RIFF", magic_offset: 0, method: SizeMethod::HeaderSize });
            }
            if at(buf, 0, b"Rar!\x1A\x07\x00") || at(buf, 0, b"Rar!\x1A\x07\x01\x00") {
                return Some(Format { id: "rar", ext: "rar", magic: b"Rar!\x1A\x07\x00", magic_offset: 0, method: SizeMethod::Cap });
            }
            None
        }
        b'f' => at(buf, 0, b"fLaC").then_some(Format { id: "flac", ext: "flac", magic: b"fLaC", magic_offset: 0, method: SizeMethod::Cap }),
        b'%' => at(buf, 0, b"%PDF-").then_some(Format { id: "pdf", ext: "pdf", magic: b"%PDF-", magic_offset: 0, method: SizeMethod::Footer }),
        b'P' => at(buf, 0, b"PK\x03\x04").then_some(Format { id: "zip", ext: "zip", magic: b"PK\x03\x04", magic_offset: 0, method: SizeMethod::Structure }),
        b'7' => at(buf, 0, b"7z\xBC\xAF\x27\x1C").then_some(Format { id: "7z", ext: "7z", magic: b"7z\xBC\xAF\x27\x1C", magic_offset: 0, method: SizeMethod::HeaderSize }),
        0xD0 => at(buf, 0, b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1").then_some(Format { id: "doc", ext: "doc", magic: b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1", magic_offset: 0, method: SizeMethod::Cap }),
        0x1A => at(buf, 0, b"\x1A\x45\xDF\xA3").then_some(Format { id: "mkv", ext: "mkv", magic: b"\x1A\x45\xDF\xA3", magic_offset: 0, method: SizeMethod::Cap }),
        _ => None,
    }
}

/// Distinguish formats that share a magic: RIFF -> wav vs avi,
/// ftyp -> mp4 vs mov, ZIP -> zip vs docx/xlsx/pptx (needs the file).
/// `probe` reads bytes from the source at absolute offsets.
pub fn refine<F: FileExt>(fmt: Format, probe: &F, file_start: u64, max_size: u64) -> Format {
    match fmt.id {
        "wav" | "avi" => {
            let mut kind = [0u8; 4];
            if probe.read_at(&mut kind, file_start + 8).unwrap_or(0) == 4 {
                if &kind == b"AVI " {
                    return Format { id: "avi", ext: "avi", magic: b"RIFF", magic_offset: 0, method: SizeMethod::HeaderSize };
                }
                if &kind == b"WAVE" {
                    return Format { id: "wav", ext: "wav", magic: b"RIFF", magic_offset: 0, method: SizeMethod::HeaderSize };
                }
            }
            fmt
        }
        "mp4" => {
            let mut brand = [0u8; 4];
            if probe.read_at(&mut brand, file_start + 8).unwrap_or(0) == 4 && &brand == b"qt  " {
                return Format { id: "mov", ext: "mov", magic: b"ftyp", magic_offset: 4, method: SizeMethod::Structure };
            }
            fmt
        }
        "zip" => refine_zip(probe, file_start, max_size).unwrap_or(fmt),
        _ => fmt,
    }
}

/// Read the ZIP central directory (via the End of Central Directory
/// record) and classify Office documents by their member names.
fn refine_zip<F: FileExt>(probe: &F, file_start: u64, max_size: u64) -> Option<Format> {
    let eocd = find_eocd(probe, file_start, max_size)?;
    let cd_offset = read_u32(probe, eocd + 16)? as u64;
    let cd_size = read_u32(probe, eocd + 12)? as u64;
    let cd_start = file_start + cd_offset;
    let cd_end = cd_start.saturating_add(cd_size);
    let mut buf = vec![0u8; 4096];
    let mut pos = cd_start;
    let mut names: Vec<u8> = Vec::new();
    while pos < cd_end {
        // Read only up to the end of the central directory: reading past
        // it would pick up the *next* file's names and misclassify.
        let want = ((cd_end - pos) as usize).min(4096);
        let n = probe.read_at(&mut buf[..want], pos).unwrap_or(0);
        if n == 0 {
            break;
        }
        names.extend_from_slice(&buf[..n]);
        pos += n as u64;
        if names.len() > 65536 {
            break;
        }
    }
    let text = String::from_utf8_lossy(&names);
    let (id, ext) = if text.contains("word/document.xml") {
        ("docx", "docx")
    } else if text.contains("xl/workbook.xml") {
        ("xlsx", "xlsx")
    } else if text.contains("ppt/presentation.xml") {
        ("pptx", "pptx")
    } else {
        return None;
    };
    Some(Format { id, ext, magic: b"PK\x03\x04", magic_offset: 0, method: SizeMethod::Structure })
}

/// Locate the End of Central Directory record; returns its absolute offset.
pub fn find_eocd<F: FileExt>(probe: &F, file_start: u64, max_size: u64) -> Option<u64> {
    // EOCD is within the last 64 KiB + 22 bytes of the file; search forward
    // in 64 KiB steps from the start (files may be large, but the scan is
    // bounded by max_size).
    let mut buf = vec![0u8; 65536];
    let mut pos = file_start;
    let limit = file_start.saturating_add(max_size);
    while pos < limit {
        let n = probe.read_at(&mut buf, pos).unwrap_or(0);
        if n == 0 {
            break;
        }
        for i in 0..n.saturating_sub(22) {
            if &buf[i..i + 4] == b"PK\x05\x06" {
                return Some(pos + i as u64);
            }
        }
        pos += n as u64;
    }
    None
}

pub fn read_u16<F: FileExt>(f: &F, off: u64) -> Option<u16> {
    let mut b = [0u8; 2];
    if f.read_at(&mut b, off).unwrap_or(0) == 2 {
        Some(u16::from_le_bytes(b))
    } else {
        None
    }
}

pub fn read_u32<F: FileExt>(f: &F, off: u64) -> Option<u32> {
    let mut b = [0u8; 4];
    if f.read_at(&mut b, off).unwrap_or(0) == 4 {
        Some(u32::from_le_bytes(b))
    } else {
        None
    }
}

pub fn read_u32_be<F: FileExt>(f: &F, off: u64) -> Option<u32> {
    let mut b = [0u8; 4];
    if f.read_at(&mut b, off).unwrap_or(0) == 4 {
        Some(u32::from_be_bytes(b))
    } else {
        None
    }
}

pub fn read_u64<F: FileExt>(f: &F, off: u64) -> Option<u64> {
    let mut b = [0u8; 8];
    if f.read_at(&mut b, off).unwrap_or(0) == 8 {
        Some(u64::from_le_bytes(b))
    } else {
        None
    }
}

/// Search forward from `start` for `needle`, up to `limit`. Returns the
/// absolute offset of the first match, or None.
pub fn find_forward<F: FileExt>(f: &F, start: u64, limit: u64, needle: &[u8]) -> Option<u64> {
    let mut buf = vec![0u8; 65536];
    let mut pos = start;
    let mut tail: Vec<u8> = Vec::new();
    while pos < limit {
        let n = f.read_at(&mut buf, pos).unwrap_or(0);
        if n == 0 {
            break;
        }
        let mut window = std::mem::take(&mut tail);
        window.extend_from_slice(&buf[..n]);
        if let Some(idx) = find_subslice(&window, needle) {
            return Some(pos - (window.len() - n) as u64 + idx as u64);
        }
        let keep = needle.len().saturating_sub(1);
        tail = window[window.len().saturating_sub(keep)..].to_vec();
        pos += n as u64;
    }
    None
}

pub fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }
    haystack.windows(needle.len()).position(|w| w == needle)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identifies_jpeg_png_zip() {
        assert_eq!(identify_at(b"\xFF\xD8\xFF\xE0rest").unwrap().id, "jpg");
        assert_eq!(identify_at(b"\x89PNG\r\n\x1A\nrest").unwrap().id, "png");
        assert_eq!(identify_at(b"PK\x03\x04rest").unwrap().id, "zip");
        assert!(identify_at(b"nothing here at all").is_none());
    }

    #[test]
    fn identifies_mp4_by_ftyp_offset() {
        let mut buf = vec![0u8; 16];
        buf[4..8].copy_from_slice(b"ftyp");
        assert_eq!(identify_at(&buf).unwrap().id, "mp4");
    }

    #[test]
    fn dispatch_agrees_with_table_scan() {
        // The first-byte dispatch must give the same answer as the
        // original loop over FORMATS, for every format's own magic and
        // for a spread of non-matching first bytes.
        fn loop_identify(buf: &[u8]) -> Option<Format> {
            for fmt in FORMATS {
                let start = fmt.magic_offset;
                if buf.len() >= start + fmt.magic.len()
                    && &buf[start..start + fmt.magic.len()] == fmt.magic
                {
                    return Some(*fmt);
                }
            }
            None
        }
        for fmt in FORMATS {
            let mut buf = vec![0u8; fmt.magic_offset + fmt.magic.len() + 4];
            buf[fmt.magic_offset..fmt.magic_offset + fmt.magic.len()]
                .copy_from_slice(fmt.magic);
            assert_eq!(
                identify_at(&buf).map(|f| f.id),
                loop_identify(&buf).map(|f| f.id),
                "mismatch for format {}",
                fmt.id
            );
        }
        for first in [0x00u8, 0x01, 0x41, 0xFF, 0x20, 0x7F] {
            let buf = [first, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77];
            assert_eq!(
                identify_at(&buf).map(|f| f.id),
                loop_identify(&buf).map(|f| f.id),
                "mismatch for first byte {:#x}",
                first
            );
        }
    }

    #[test]
    fn finds_subslice() {
        assert_eq!(find_subslice(b"abcde", b"cd"), Some(2));
        assert_eq!(find_subslice(b"abc", b"xyz"), None);
    }
}
