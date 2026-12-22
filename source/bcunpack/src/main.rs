// Reads jobs from stdin: "<pool> <file_off> <file_len> <codec> <bc> <out_size> <out_path>"
// codec 0 = stored, 8 = zlib, 1 = BCPack, 7 = zlib then BCPack (guess). Writes decoded bytes to out_path.
use std::io::{BufRead, Read, Seek, SeekFrom, Write};
use larp_formats::bcpack;

fn inflate(src: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    if flate2::read::ZlibDecoder::new(src).read_to_end(&mut out).is_ok() && !out.is_empty() { return out; }
    out.clear();
    let _ = flate2::read::DeflateDecoder::new(src).read_to_end(&mut out);
    out
}

fn main() {
    let tables = bcpack::Tables::builtin().expect("tables");
    let stdin = std::io::stdin();
    let mut ok = 0; let mut bad = 0;
    for line in stdin.lock().lines() {
        let line = line.unwrap();
        let p: Vec<&str> = line.split('\t').collect();
        if p.len() < 7 { continue; }
        let (off, len, codec, bc, outsz): (u64, usize, u32, u8, usize) =
            (p[1].parse().unwrap(), p[2].parse().unwrap(), p[3].parse().unwrap(), p[4].parse().unwrap(), p[5].parse().unwrap());
        let mut f = std::fs::File::open(p[0]).unwrap();
        f.seek(SeekFrom::Start(off)).unwrap();
        let mut raw = vec![0u8; len]; f.read_exact(&mut raw).unwrap();
        let src = match codec { 7 | 8 => inflate(&raw), _ => raw };
        let mut dst = vec![0u8; outsz];
        let r: Result<(), String> = match codec {
            0 | 8 => { let n = src.len().min(outsz); dst[..n].copy_from_slice(&src[..n]); Ok(()) }
            1 | 7 => bcpack::decode(bc, &src, &mut dst, &tables).map_err(|e| e.0.to_string()),
            c => Err(format!("codec {c}")),
        };
        match r {
            Ok(()) => { std::fs::File::create(p[6]).unwrap().write_all(&dst).unwrap(); ok += 1; }
            Err(e) => { eprintln!("fail {}: {}", p[6], e); bad += 1; }
        }
    }
    eprintln!("decoded {ok}, failed {bad}");
}
