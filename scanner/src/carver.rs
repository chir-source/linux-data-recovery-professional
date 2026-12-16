//! Sector-by-sector carving.
//!
//! The scan reads the source sequentially in 1 MiB chunks (with a 64
//! byte overlap so a signature split across a chunk boundary is still
//! found). When a signature is found, the file's size is determined by
//! a separate random-access probe handle — the sequential scan is never
//! disturbed by the probing reads.
//!
//! Size determination, by method:
//! - HeaderSize: read the size field (WAV/AVI RIFF size + 8, BMP file
//!   size, 7z next-header offset+size + 32).
//! - Footer: search forward for the end marker (JPEG FFD9, GIF 0x3B,
//!   PDF %%EOF).
//! - Structure: walk the format (PNG chunks to IEND, MP4/MOV boxes,
//!   ZIP EOCD + central-directory classification, TIFF IFD strip
//!   extents, MP3 frame walk).
//! - Cap: no reliable end (FLAC audio, MKV, RAR, DOC, TIFF fallback).
//!   Size is the next known signature or `cap` bytes, whichever is
//!   first; confidence is low and the file is flagged as such.
//!
//! After a reliably-sized file the scan skips to its end, so signatures
//! nested inside a recovered file are not reported twice. After a
//! cap-sized file the scan advances one sector, so a real file hiding
//! behind a capped one can still be found.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::os::unix::fs::FileExt;

use crate::signatures::{
    find_eocd, find_forward, identify_at, read_u16, read_u32, read_u32_be, read_u64, refine,
    Confidence, Format, SizeMethod, OVERLAP, SCAN_CHUNK,
};

pub const SECTOR: u64 = 512;
pub const CAP_SIZE: u64 = 64 * 1024 * 1024;

#[derive(Debug, Clone)]
pub struct CarvedFile {
    pub offset: u64,
    pub size: u64,
    pub format: Format,
    pub confidence: Confidence,
    pub method: &'static str,
}

pub struct Carver {
    pub max_file_size: u64,
    pub formats: Vec<String>, // empty = all
    pub cap_size: u64,
}

impl Default for Carver {
    fn default() -> Self {
        Carver { max_file_size: 512 * 1024 * 1024, formats: Vec::new(), cap_size: CAP_SIZE }
    }
}

impl Carver {
    pub fn wanted(&self, id: &str) -> bool {
        self.formats.is_empty() || self.formats.iter().any(|f| f == id)
    }

    /// Determine a carved file's size starting at `start`. Returns
    /// (size, confidence, method-name). `probe` is a random-access handle.
    /// Size 0 means "not actually a file" — the candidate is suppressed
    /// (a 2–3 byte magic matches random data far too often to report).
    pub fn determine_size(&self, probe: &File, fmt: Format, start: u64, total: u64) -> (u64, Confidence, &'static str) {
        let limit = (start + self.max_file_size).min(total);
        // Cheap plausibility checks for short magics, before any sizing.
        match fmt.id {
            "jpg" => {
                // A real JPEG starts SOI + a valid marker (APP0/APP1/DQT/
                // SOF/SOS/...). Random FFD8FF bytes almost never do.
                let mut b = [0u8; 4];
                if probe.read_at(&mut b, start).unwrap_or(0) != 4 {
                    return (0, Confidence::Low, "short-read");
                }
                const MARKERS: &[u8] = &[
                    0xC0, 0xC1, 0xC2, 0xC4, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB,
                    0xCC, 0xCD, 0xCE, 0xCF, 0xDA, 0xDB, 0xDD, 0xDE, 0xDF, 0xE0,
                    0xE1, 0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA,
                    0xEB, 0xEC, 0xED, 0xEE, 0xEF, 0xFE,
                ];
                if b[2] != 0xFF || !MARKERS.contains(&b[3]) {
                    return (0, Confidence::Low, "not-a-jpeg");
                }
            }
            "wav" | "avi" => {
                let mut kind = [0u8; 4];
                if probe.read_at(&mut kind, start + 8).unwrap_or(0) != 4
                    || (&kind != b"WAVE" && &kind != b"AVI ")
                {
                    return (0, Confidence::Low, "not-riff-media");
                }
            }
            "bmp" => {
                // Reserved bytes must be zero and the pixel-data offset sane.
                let mut hdr = [0u8; 14];
                if probe.read_at(&mut hdr, start).unwrap_or(0) != 14 {
                    return (0, Confidence::Low, "short-read");
                }
                let data_off = u32::from_le_bytes([hdr[10], hdr[11], hdr[12], hdr[13]]);
                if hdr[6] != 0 || hdr[7] != 0 || hdr[8] != 0 || hdr[9] != 0
                    || data_off < 14 || data_off > 65536
                {
                    return (0, Confidence::Low, "not-a-bmp");
                }
            }
            _ => {}
        }
        match fmt.method {
            SizeMethod::HeaderSize => self.size_from_header(probe, fmt, start, limit),
            SizeMethod::Footer => self.size_from_footer(probe, fmt, start, limit),
            SizeMethod::Structure => self.size_from_structure(probe, fmt, start, limit),
            SizeMethod::Cap => self.size_capped(probe, start, limit),
        }
    }

    fn size_from_header(&self, probe: &File, fmt: Format, start: u64, limit: u64) -> (u64, Confidence, &'static str) {
        let size = match fmt.id {
            "wav" | "avi" => read_u32(probe, start + 4).map(|s| s as u64 + 8),
            "bmp" => read_u32(probe, start + 2).map(|s| s as u64),
            "7z" => {
                let off = read_u64(probe, start + 12);
                let sz = read_u64(probe, start + 20);
                match (off, sz) {
                    (Some(o), Some(s)) => Some(32 + o + s),
                    _ => None,
                }
            }
            _ => None,
        };
        match size {
            Some(s) if s >= 8 && start + s <= limit => (s, Confidence::High, "header-size"),
            Some(s) if s >= 8 => (limit - start, Confidence::Low, "header-size-truncated"),
            _ => self.size_capped(probe, start, limit),
        }
    }

    fn size_from_footer(&self, probe: &File, fmt: Format, start: u64, limit: u64) -> (u64, Confidence, &'static str) {
        let (needle, trailer): (&[u8], u64) = match fmt.id {
            "jpg" => (b"\xFF\xD9".as_slice(), 2),
            "gif" => (b"\x3B".as_slice(), 1),
            "pdf" => (b"%%EOF".as_slice(), 5),
            _ => return self.size_capped(probe, start, limit),
        };
        // Skip the header itself so a marker inside it cannot match.
        let search_from = start + fmt.magic.len() as u64 + fmt.magic_offset as u64;
        match find_forward(probe, search_from, limit, needle) {
            Some(end) => {
                let mut size = end + trailer - start;
                if fmt.id == "pdf" {
                    // Include a trailing newline after %%EOF when present.
                    let mut b = [0u8; 2];
                    if probe.read_at(&mut b, end + trailer).unwrap_or(0) >= 1
                        && (b[0] == b'\r' || b[0] == b'\n')
                    {
                        size += 1;
                        if b[0] == b'\r' && b[1] == b'\n' {
                            size += 1;
                        }
                    }
                }
                (size, Confidence::High, "footer")
            }
            None => self.size_capped(probe, start, limit),
        }
    }

    fn size_from_structure(&self, probe: &File, fmt: Format, start: u64, limit: u64) -> (u64, Confidence, &'static str) {
        match fmt.id {
            "png" => match self.png_size(probe, start, limit) {
                Some(s) => (s, Confidence::High, "png-chunks"),
                None => self.size_capped(probe, start, limit),
            },
            "mp4" | "mov" => match self.mp4_size(probe, start, limit) {
                Some(s) => (s, Confidence::High, "mp4-boxes"),
                None => self.size_capped(probe, start, limit),
            },
            "zip" | "docx" | "xlsx" | "pptx" => match self.zip_size(probe, start, limit) {
                Some(s) => (s, Confidence::High, "zip-eocd"),
                None => self.size_capped(probe, start, limit),
            },
            "tiff" | "cr2" => match self.tiff_size(probe, start, limit) {
                Some(s) => (s, Confidence::Medium, "tiff-ifd"),
                None => self.size_capped(probe, start, limit),
            },
            "mp3" => match self.mp3_size(probe, start, limit) {
                Some(s) => (s, Confidence::Medium, "mp3-frames"),
                // A 2-byte sync matches random data constantly; without
                // three consecutive valid frames this is not an MP3.
                None => (0, Confidence::Low, "no-mp3-frames"),
            },
            _ => self.size_capped(probe, start, limit),
        }
    }

    fn png_size(&self, probe: &File, start: u64, limit: u64) -> Option<u64> {
        let mut pos = start + 8; // after the 8-byte signature
        loop {
            if pos + 8 > limit {
                return None;
            }
            let len = read_u32_be(probe, pos)? as u64;
            let mut typ = [0u8; 4];
            if probe.read_at(&mut typ, pos + 4).unwrap_or(0) != 4 {
                return None;
            }
            if len > (1 << 31) {
                return None;
            }
            let chunk_end = pos + 8 + len + 4; // header + data + CRC
            if &typ == b"IEND" {
                return Some(chunk_end - start);
            }
            if chunk_end <= pos || chunk_end > limit {
                return None;
            }
            pos = chunk_end;
        }
    }

    fn mp4_size(&self, probe: &File, start: u64, limit: u64) -> Option<u64> {
        // Walk top-level boxes while they parse. The file ends at the last
        // valid box boundary before the first invalid one — but only if we
        // have seen an mdat or moov box (a lone ftyp box is not a file).
        let mut pos = start;
        let mut seen_media = false;
        loop {
            if pos + 8 > limit {
                return None;
            }
            let mut size = read_u32_be(probe, pos)? as u64;
            let mut typ = [0u8; 4];
            if probe.read_at(&mut typ, pos + 4).unwrap_or(0) != 4 {
                return if seen_media { Some(pos - start) } else { None };
            }
            if !typ.iter().all(|b| (0x20..0x7f).contains(b)) {
                return if seen_media { Some(pos - start) } else { None };
            }
            if &typ == b"mdat" || &typ == b"moov" {
                seen_media = true;
            }
            let mut header = 8u64;
            if size == 1 {
                size = read_u64_be(probe, pos + 8)?;
                header = 16;
            } else if size == 0 {
                // Box runs to end of file.
                return if seen_media { Some(limit - start) } else { None };
            }
            if size < header || pos + size > limit {
                return if seen_media { Some(pos - start) } else { None };
            }
            pos += size;
        }
    }

    fn zip_size(&self, probe: &File, start: u64, limit: u64) -> Option<u64> {
        let eocd = find_eocd(probe, start, self.max_file_size.min(limit - start))?;
        let comment_len = read_u16(probe, eocd + 20)? as u64;
        Some(eocd + 22 + comment_len - start)
    }

    fn tiff_size(&self, probe: &File, start: u64, limit: u64) -> Option<u64> {
        // Byte order from the first two bytes.
        let mut order = [0u8; 2];
        probe.read_at(&mut order, start).ok()?;
        let le = order == *b"II";
        let read32 = |off: u64| -> Option<u32> {
            let mut b = [0u8; 4];
            if probe.read_at(&mut b, off).unwrap_or(0) != 4 {
                return None;
            }
            Some(if le { u32::from_le_bytes(b) } else { u32::from_be_bytes(b) })
        };
        let read16 = |off: u64| -> Option<u16> {
            let mut b = [0u8; 2];
            if probe.read_at(&mut b, off).unwrap_or(0) != 2 {
                return None;
            }
            Some(if le { u16::from_le_bytes(b) } else { u16::from_be_bytes(b) })
        };
        let ifd_off = read32(start + 4)? as u64;
        if ifd_off == 0 || start + ifd_off > limit {
            return None;
        }
        let count = read16(start + ifd_off)? as u64;
        if count == 0 || count > 512 {
            return None;
        }
        let mut max_end = start + ifd_off + 2 + count * 12 + 4;
        for i in 0..count {
            let entry = start + ifd_off + 2 + i * 12;
            let tag = read16(entry)?;
            let typ = read16(entry + 2)?;
            let n = read32(entry + 4)? as u64;
            let val_off = entry + 8;
            // Type sizes: 1=BYTE,2=ASCII,3=SHORT,4=LONG,5=RATIONAL,...
            let type_size: u64 = match typ {
                1 | 2 | 6 | 7 => 1,
                3 | 8 => 2,
                4 | 9 | 11 => 4,
                5 | 10 | 12 => 8,
                _ => continue,
            };
            let total_bytes = n * type_size;
            if tag == 273 || tag == 279 {
                // StripOffsets / StripByteCounts: inline value or offset.
                if total_bytes <= 4 {
                    let v = read32(val_off)?;
                    if tag == 273 {
                        max_end = max_end.max(start + v as u64);
                    }
                } else {
                    let arr_off = read32(val_off)? as u64;
                    // Read the array (cap at 256 entries).
                    let mut j = 0;
                    while j < n.min(256) {
                        let v = if type_size == 2 {
                            read16(start + arr_off + j * 2)? as u32
                        } else {
                            read32(start + arr_off + j * 4)?
                        };
                        if tag == 273 {
                            max_end = max_end.max(start + v as u64);
                        }
                        j += 1;
                    }
                }
            }
            if tag == 279 && total_bytes <= 4 {
                // StripByteCounts inline: end = offset + count is handled
                // by pairing with StripOffsets below; approximate here.
                let _ = read32(val_off);
            }
        }
        if max_end <= start {
            return None;
        }
        // Add the last strip's byte count when we can find it (single-strip
        // files, the common case): re-read tag 279 inline value.
        let mut end = max_end;
        for i in 0..count {
            let entry = start + ifd_off + 2 + i * 12;
            if read16(entry)? == 279 {
                let typ = read16(entry + 2)?;
                let n = read32(entry + 4)?;
                if n == 1 {
                    let cnt = if typ == 3 {
                        read16(entry + 8)? as u64
                    } else {
                        read32(entry + 8)? as u64
                    };
                    // Find the (single) strip offset to add the count.
                    for j in 0..count {
                        let e2 = start + ifd_off + 2 + j * 12;
                        if read16(e2)? == 273 {
                            let off = read32(e2 + 8)? as u64;
                            end = end.max(start + off + cnt);
                        }
                    }
                }
            }
        }
        if end > limit || end <= start {
            None
        } else {
            Some(end - start)
        }
    }

    fn mp3_size(&self, probe: &File, start: u64, limit: u64) -> Option<u64> {
        let mut pos = start;
        // Skip an ID3v2 tag: "ID3" + version(2) + flags(1) + synchsafe size(4).
        let mut hdr = [0u8; 10];
        if probe.read_at(&mut hdr, pos).unwrap_or(0) == 10 && &hdr[0..3] == b"ID3" {
            let size = ((hdr[6] as u64 & 0x7f) << 21)
                | ((hdr[7] as u64 & 0x7f) << 14)
                | ((hdr[8] as u64 & 0x7f) << 7)
                | (hdr[9] as u64 & 0x7f);
            pos += 10 + size;
        }
        let mut frames = 0u32;
        let mut last_end = pos;
        while pos + 4 <= limit {
            let mut b = [0u8; 4];
            if probe.read_at(&mut b, pos).unwrap_or(0) != 4 {
                break;
            }
            let len = match mp3_frame_len(&b) {
                Some(l) if l >= 4 => l as u64,
                _ => break,
            };
            if pos + len > limit {
                break;
            }
            pos += len;
            frames += 1;
            last_end = pos;
            if frames > 100_000 {
                break;
            }
        }
        if frames >= 3 {
            Some(last_end - start)
        } else {
            None
        }
    }

    /// Cap-based size: next *strong* signature, or `cap` bytes.
    /// Only signatures of 4+ bytes (or a JPEG with a valid marker byte)
    /// end a capped file: 2-byte magics (BMP, MP3 sync) occur by chance
    /// roughly once per 64 KiB of random data and would cut every capped
    /// file short.
    fn size_capped(&self, probe: &File, start: u64, limit: u64) -> (u64, Confidence, &'static str) {
        let cap_end = (start + self.cap_size).min(limit);
        let mut buf = vec![0u8; 65536];
        let mut pos = start + 1;
        while pos < cap_end {
            let n = probe.read_at(&mut buf, pos).unwrap_or(0);
            if n == 0 {
                break;
            }
            for i in 0..n {
                if is_strong_signature_at(&buf[i..n]) {
                    let found = pos + i as u64;
                    if found > start {
                        return (found - start, Confidence::Low, "cap-next-signature");
                    }
                }
            }
            pos += n as u64;
        }
        (cap_end - start, Confidence::Low, "cap")
    }
}

/// True when `buf` starts with a signature strong enough to end a
/// cap-sized file: 4+ byte magics, or a JPEG whose marker byte is valid.
fn is_strong_signature_at(buf: &[u8]) -> bool {
    let Some(fmt) = identify_at(buf) else {
        return false;
    };
    if fmt.magic.len() >= 4 {
        return true;
    }
    if fmt.id == "jpg" {
        const MARKERS: &[u8] = &[
            0xC0, 0xC1, 0xC2, 0xC4, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCC,
            0xCD, 0xCE, 0xCF, 0xDA, 0xDB, 0xDD, 0xDE, 0xDF, 0xE0, 0xE1, 0xE2,
            0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xEB, 0xEC, 0xED,
            0xEE, 0xEF, 0xFE,
        ];
        return buf.len() > 3 && buf[2] == 0xFF && MARKERS.contains(&buf[3]);
    }
    false
}

/// MPEG audio frame length in bytes, or None if the header is invalid.
/// Supports MPEG-1/2/2.5, Layers I/II/III (tables for the common cases).
fn mp3_frame_len(h: &[u8; 4]) -> Option<usize> {
    if h[0] != 0xFF || (h[1] & 0xE0) != 0xE0 {
        return None;
    }
    let version = (h[1] >> 3) & 0x03; // 0=MPEG2.5, 1=res, 2=MPEG2, 3=MPEG1
    let layer = (h[1] >> 1) & 0x03; // 1=III, 2=II, 3=I
    if version == 1 || layer == 0 {
        return None;
    }
    let bitrate_idx = (h[2] >> 4) & 0x0F;
    let sample_idx = (h[2] >> 2) & 0x03;
    if bitrate_idx == 0 || bitrate_idx == 15 || sample_idx == 3 {
        return None;
    }
    // Bitrate tables [version][layer][index] in kbps.
    let bitrates: [[[u16; 15]; 3]; 2] = [
        // MPEG1: Layer I, II, III
        [
            [32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 0],
            [32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0],
            [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0],
        ],
        // MPEG2/2.5: Layer I, II, III
        [
            [32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 0],
            [8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0],
            [8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0],
        ],
    ];
    let sample_rates: [[u16; 3]; 3] = [
        [44100, 48000, 32000], // MPEG1
        [22050, 24000, 16000], // MPEG2
        [11025, 12000, 8000],  // MPEG2.5
    ];
    let v = if version == 3 { 0 } else { 1 };
    let li = (3 - layer) as usize; // Layer I=0, II=1, III=2
    let bitrate = bitrates[v][li][bitrate_idx as usize - 1] as usize;
    let sr_table = match version {
        3 => 0,
        2 => 1,
        _ => 2,
    };
    let sample_rate = sample_rates[sr_table][sample_idx as usize] as usize;
    let padding = ((h[2] >> 1) & 0x01) as usize;
    let frame_len = match layer {
        3 => (12 * bitrate * 1000 / sample_rate + padding) * 4, // Layer I
        2 => 144 * bitrate * 1000 / sample_rate + padding,      // Layer II
        _ => {
            let mult = if version == 3 { 144 } else { 72 };
            mult * bitrate * 1000 / sample_rate + padding // Layer III
        }
    };
    if frame_len == 0 {
        None
    } else {
        Some(frame_len)
    }
}

fn read_u64_be(f: &File, off: u64) -> Option<u64> {
    let mut b = [0u8; 8];
    if f.read_at(&mut b, off).unwrap_or(0) == 8 {
        Some(u64::from_be_bytes(b))
    } else {
        None
    }
}

/// Length of the source in bytes. `metadata().len()` is 0 for block
/// devices, which would make a deep scan of a real partition read
/// nothing and "complete" instantly with no files. Seeking to the end
/// asks the kernel: lseek(SEEK_END) returns the device size for block
/// devices and the file size for regular files. Falls back to the
/// metadata length if the seek fails or reports 0 (empty file).
fn source_len(file: &mut File) -> std::io::Result<u64> {
    match file.seek(SeekFrom::End(0)) {
        Ok(len) if len > 0 => Ok(len),
        _ => Ok(file.metadata()?.len()),
    }
}

/// Scan `source` from `start` to `end` (or EOF), calling `on_file` for
/// each carved file and `on_progress` with (offset, total) periodically.
/// Returns the number of files found.
pub fn scan<F, P>(
    source: &str,
    start: u64,
    end: Option<u64>,
    carver: &Carver,
    mut on_file: F,
    mut on_progress: P,
) -> std::io::Result<usize>
where
    F: FnMut(CarvedFile),
    P: FnMut(u64, u64),
{
    let mut scan_file = File::open(source)?;
    let total = {
        let len = source_len(&mut scan_file)?;
        match end {
            Some(e) => e.min(len),
            None => len,
        }
    };
    let probe = File::open(source)?;
    let mut found = 0usize;
    let mut pos = start;
    let mut buf = vec![0u8; SCAN_CHUNK];
    let mut text_run_start: Option<u64> = None;
    let mut text_run_len: u64 = 0;
    // Offsets already reported: the chunk-overlap rewind re-reads the
    // last 64 bytes, so a signature there must not be reported twice.
    let mut reported: std::collections::HashSet<u64> = std::collections::HashSet::new();

    scan_file.seek(SeekFrom::Start(start))?;
    while pos < total {
        let want = ((total - pos) as usize).min(SCAN_CHUNK);
        let n = scan_file.read(&mut buf[..want])?;
        if n == 0 {
            break;
        }
        let chunk_start = pos;
        let chunk_end = chunk_start + n as u64;
        let mut jumped = false;
        let mut i = 0usize;
        while i < n {
            let slice = &buf[i..n];
            if let Some(fmt) = identify_at(slice) {
                let at = chunk_start + i as u64;
                if !reported.contains(&at) && (carver.wanted(fmt.id) || carver.wanted("all")) {
                    let refined = refine(fmt, &probe, at, carver.max_file_size);
                    if carver.wanted(refined.id) {
                        let (size, confidence, method) =
                            carver.determine_size(&probe, refined, at, total);
                        if size >= 8 {
                            reported.insert(at);
                            on_file(CarvedFile {
                                offset: at,
                                size,
                                format: refined,
                                confidence,
                                method,
                            });
                            found += 1;
                            // The found file's bytes interrupt any open
                            // text run: flush it first (its bytes end at
                            // the file's start), then skip past the file.
                            if let Some(run_start) = text_run_start.take() {
                                if text_run_len >= 512 && carver.wanted("txt") {
                                    on_file(CarvedFile {
                                        offset: run_start,
                                        size: text_run_len,
                                        format: Format {
                                            id: "txt",
                                            ext: "txt",
                                            magic: b"",
                                            magic_offset: 0,
                                            method: SizeMethod::Cap,
                                        },
                                        confidence: Confidence::Low,
                                        method: "text-run",
                                    });
                                    found += 1;
                                }
                                text_run_len = 0;
                            }
                            // Skip past reliably-sized files; advance one
                            // sector past cap-sized ones.
                            let skip = if confidence == Confidence::Low {
                                SECTOR
                            } else {
                                size
                            };
                            let next = at + skip;
                            if next > chunk_end {
                                // Jump the sequential reader ahead.
                                pos = next;
                                scan_file.seek(SeekFrom::Start(pos))?;
                                jumped = true;
                                break;
                            } else {
                                i = (next - chunk_start) as usize;
                                continue;
                            }
                        }
                    }
                }
            }
            // Text-run tracking (TXT carving): printable ASCII runs.
            let b = slice[0];
            let printable = b == 0x09 || b == 0x0A || b == 0x0D || (0x20..0x7F).contains(&b);
            let abs = chunk_start + i as u64;
            if printable {
                if text_run_start.is_none() {
                    text_run_start = Some(abs);
                    text_run_len = 0;
                }
                text_run_len += 1;
            } else if let Some(run_start) = text_run_start.take() {
                if text_run_len >= 512 && carver.wanted("txt") {
                    on_file(CarvedFile {
                        offset: run_start,
                        size: text_run_len,
                        format: Format {
                            id: "txt",
                            ext: "txt",
                            magic: b"",
                            magic_offset: 0,
                            method: SizeMethod::Cap,
                        },
                        confidence: Confidence::Low,
                        method: "text-run",
                    });
                    found += 1;
                }
                text_run_len = 0;
            }
            i += 1;
        }
        if jumped {
            on_progress(pos, total);
            continue;
        }
        pos = chunk_end;
        on_progress(pos, total);
        // Rewind the reader by OVERLAP so a signature split across the
        // chunk boundary is still found. The overlap bytes are counted
        // twice for an open text run — subtract them once here; they are
        // re-counted when the next chunk is processed.
        if pos < total && n == SCAN_CHUNK {
            if text_run_start.is_some() {
                text_run_len = text_run_len.saturating_sub(OVERLAP as u64);
            }
            pos -= OVERLAP as u64;
            scan_file.seek(SeekFrom::Start(pos))?;
        }
    }
    // A text run reaching EOF.
    if let Some(run_start) = text_run_start {
        if text_run_len >= 512 && carver.wanted("txt") {
            on_file(CarvedFile {
                offset: run_start,
                size: text_run_len,
                format: Format {
                    id: "txt",
                    ext: "txt",
                    magic: b"",
                    magic_offset: 0,
                    method: SizeMethod::Cap,
                },
                confidence: Confidence::Low,
                method: "text-run",
            });
            found += 1;
        }
    }
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn tmp_file(bytes: &[u8]) -> File {
        // Unique per test: Rust runs tests in parallel threads in one
        // process, so a pid-only name would race between tests.
        static COUNTER: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let n = COUNTER.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        let path = std::env::temp_dir()
            .join(format!("ldr-test-{}-{}", std::process::id(), n));
        let mut f = File::create(&path).unwrap();
        f.write_all(bytes).unwrap();
        drop(f);
        File::open(&path).unwrap()
    }

    #[test]
    fn mp3_frame_len_known_values() {
        // MPEG1 Layer III, 128 kbps, 44100 Hz, no padding:
        // 144*128000/44100 = 417 bytes.
        let hdr = [0xFF, 0xFB, 0x90, 0x00];
        assert_eq!(mp3_frame_len(&hdr), Some(417));
        assert_eq!(mp3_frame_len(&[0x00, 0x00, 0x00, 0x00]), None);
    }

    #[test]
    fn jpeg_footer_size() {
        let mut data = vec![0u8; 100];
        data[0..4].copy_from_slice(b"\xFF\xD8\xFF\xE0"); // SOI + APP0 marker
        data[50..52].copy_from_slice(b"\xFF\xD9");
        let probe = tmp_file(&data);
        let carver = Carver::default();
        let fmt = Format { id: "jpg", ext: "jpg", magic: b"\xFF\xD8\xFF", magic_offset: 0, method: SizeMethod::Footer };
        let (size, conf, method) = carver.determine_size(&probe, fmt, 0, 100);
        assert_eq!(size, 52);
        assert_eq!(conf, Confidence::High);
        assert_eq!(method, "footer");
    }

    #[test]
    fn wav_header_size() {
        let mut data = vec![0u8; 100];
        data[0..4].copy_from_slice(b"RIFF");
        data[4..8].copy_from_slice(&92u32.to_le_bytes());
        data[8..12].copy_from_slice(b"WAVE");
        let probe = tmp_file(&data);
        let carver = Carver::default();
        let fmt = Format { id: "wav", ext: "wav", magic: b"RIFF", magic_offset: 0, method: SizeMethod::HeaderSize };
        let (size, conf, _) = carver.determine_size(&probe, fmt, 0, 100);
        assert_eq!(size, 100);
        assert_eq!(conf, Confidence::High);
    }

    #[test]
    fn source_len_reports_real_size() {
        // Regression: metadata().len() is 0 for block devices, which
        // made deep scans of real partitions complete instantly with
        // no files. source_len must report the true length.
        let data = vec![0u8; 100_000];
        let mut f = tmp_file(&data);
        assert_eq!(source_len(&mut f).unwrap(), 100_000);
    }

    #[test]
    fn scan_reports_total_and_finds_embedded_file() {
        static COUNTER: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let n = COUNTER.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        let path = std::env::temp_dir()
            .join(format!("ldr-scan-test-{}-{}", std::process::id(), n));
        let mut data = vec![0u8; 64 * 1024];
        data[4096..4100].copy_from_slice(b"\xFF\xD8\xFF\xE0");
        data[4146..4148].copy_from_slice(b"\xFF\xD9");
        std::fs::write(&path, &data).unwrap();
        let carver = Carver::default();
        let mut offsets = Vec::new();
        let mut totals = Vec::new();
        let found = scan(
            path.to_str().unwrap(),
            0,
            None,
            &carver,
            |f| offsets.push(f.offset),
            |_offset, total| totals.push(total),
        )
        .unwrap();
        assert_eq!(found, 1);
        assert_eq!(offsets, vec![4096]);
        assert!(totals.iter().all(|&t| t == 64 * 1024));
        let _ = std::fs::remove_file(&path);
    }
}
