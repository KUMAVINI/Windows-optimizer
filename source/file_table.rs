//! Every file of an NTFS drive from its master file table, which lies in a few pieces on the drive. Reading it takes
//! an administrator, but only seconds where opening every folder takes minutes. Nothing is ever written.

use std::{alloc::{alloc, dealloc, Layout}, ffi::c_void, fs::{File, OpenOptions}, os::windows::{fs::{FileExt, OpenOptionsExt}, io::AsRawHandle},
          path::Path, slice, sync::atomic::{AtomicUsize, Ordering::Relaxed}, thread};
use crate::{clean, Count, Entry, State, ONLINE_ONLY};

const NO_BUFFERING: u32 = 0x2000_0000;
const VOLUME_DATA: u32 = 0x9_0064;
const RETRIEVAL_POINTERS: u32 = 0x9_0073;
const ROOT: usize = 5;
const RESERVED: usize = 16;         // the files of NTFS itself, which no folder shows
const PIECE: u64 = 4 << 20;
const NUMBER: u64 = (1 << 48) - 1;  // a reference also holds how often its record was used

#[link(name = "kernel32")]
extern "system" {
    fn DeviceIoControl(file: *mut c_void, code: u32, input: *const c_void, input_size: u32, output: *mut c_void,
                       output_size: u32, returned: &mut u32, overlapped: *mut c_void) -> i32;
}

fn ask(file: &File, code: u32, input: &[u64], output: &mut [u64]) -> bool {
    unsafe { DeviceIoControl(file.as_raw_handle(), code, input.as_ptr().cast(), size_of_val(input) as u32,
                             output.as_mut_ptr().cast(), size_of_val(output) as u32, &mut 0, std::ptr::null_mut()) != 0 }
}

fn number(data: &[u8], at: usize, bytes: usize) -> Option<u64> {
    let mut all = [0; 8];
    all[..bytes].copy_from_slice(data.get(at..at.checked_add(bytes)?)?);
    Some(u64::from_le_bytes(all))
}

fn small(data: &[u8], at: usize, bytes: usize) -> Option<usize> { number(data, at, bytes).map(|n| n as usize) }

#[derive(Clone, Copy, Default, PartialEq)]
enum Kind { #[default] Free, File, Folder, Link }

#[derive(Clone, Copy, Default)]
struct Info { kind: Kind, size: u64, changed: u64 }

/// A name of a file in a folder. The text is only kept if it may be shown.
struct Name { id: usize, parent: usize, text: Option<String> }

#[derive(Default)]
struct Part {
    infos: Vec<(usize, Vec<Info>)>,
    names: Vec<Name>,
    more: Vec<(usize, Option<u64>, bool)>,  // what did not fit into the record of a file: its size, and whether it is a link
}

/// The last two bytes of every sector are kept elsewhere, to notice records that were only written in part.
fn repair(record: &mut [u8]) -> Option<()> {
    if record.get(..4)? != b"FILE" { return None; }
    let (at, count) = (small(record, 4, 2)?, small(record, 6, 2)?);
    let check = number(record, at, 2)?;
    for sector in 1..count {
        let end = sector * 512;
        if number(record, end - 2, 2)? != check { return None; }
        let from = at + 2 * sector;
        record.get(from..from + 2)?;
        record.copy_within(from..from + 2, end - 2);
    }
    Some(())
}

fn parse(record: &mut [u8], id: usize, limit: u64, part: &mut Part) -> Option<Info> {
    repair(record)?;
    let flags = small(record, 0x16, 2)?;
    if flags & 1 == 0 { return None; }
    let base = number(record, 0x20, 8)?;
    let owner = if base == 0 { id } else { (base & NUMBER) as usize };
    let (mut size, mut stored, mut changed, mut attributes, mut tag, mut listed) = (None, 0, 0, 0, 0, base != 0);
    let mut names = Vec::new();
    let mut at = small(record, 0x14, 2)?;
    while let Some(kind) = number(record, at, 4).filter(|&kind| kind != 0xffff_ffff) {
        let length = small(record, at + 4, 4)?;
        if length < 24 { return None; }
        let a = record.get(at..at.checked_add(length)?)?;
        let resident = a[8] == 0;
        let body = if resident { a.get(small(a, 0x14, 2)?..)?.get(..small(a, 0x10, 4)?)? } else { &[] };
        match kind {
            0x10 => (changed, attributes) = (number(body, 8, 8)?, number(body, 0x20, 4)? as u32),
            0x20 => listed = true,
            0x30 if *body.get(0x41)? != 2 => {      // 2: the short name for DOS
                let text = body.get(0x42..0x42 + 2 * body[0x40] as usize)?;
                names.push(((number(body, 0, 8)? & NUMBER) as usize, text));
            }
            0x80 if a[9] == 0 => {                  // the contents, not a stream with a name
                if resident {
                    size = Some(body.len() as u64);
                    stored = body.len() as u64;
                } else if number(a, 0x10, 8)? == 0 {
                    size = Some(number(a, 0x30, 8)?);
                    let sparse = number(a, 0xc, 2)? & 0x8001 != 0;
                    stored = number(a, if sparse { 0x40 } else { 0x28 }, 8)?;
                }
            }
            0xc0 => tag = if resident { number(body, 0, 4)? } else { 1 },
            _ => {}
        }
        at += length;
    }
    // Files that Windows has compressed are ordinary to every program, and so are those of a cloud service.
    let cloud = tag & 0xffff_0fff == 0x9000_001a;
    let link = tag != 0 && tag != 0x8000_0017 && !cloud;
    if attributes & ONLINE_ONLY != 0 { size = Some(0); }
    if cloud { size = size.map(|size| size.min(stored)); }
    let shown = flags & 2 != 0 || listed || size.unwrap_or(0) >= limit;
    for (parent, text) in names {
        let text = shown.then(|| {
            let units: Vec<u16> = text.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
            clean(&String::from_utf16_lossy(&units))
        });
        part.names.push(Name { id: owner, parent, text });
    }
    if base != 0 {
        if size.is_some() || link { part.more.push((owner, size, link)); }
        return None;
    }
    let kind = if link { Kind::Link } else if flags & 2 != 0 { Kind::Folder } else { Kind::File };
    Some(Info { kind, size: if kind == Kind::File { size.unwrap_or(0) } else { 0 }, changed })
}

/// Memory at an address that a drive can write to directly.
struct Buffer(*mut u8, Layout);

impl Buffer {
    fn new() -> Option<Buffer> {
        let layout = Layout::from_size_align(PIECE as usize, 4096).ok()?;
        let start = unsafe { alloc(layout) };
        (!start.is_null()).then(|| { unsafe { start.write_bytes(0, layout.size()) }; Buffer(start, layout) })
    }
    fn bytes(&mut self) -> &mut [u8] { unsafe { slice::from_raw_parts_mut(self.0, self.1.size()) } }
}

impl Drop for Buffer {
    fn drop(&mut self) { unsafe { dealloc(self.0, self.1) } }
}

/// Nothing if this is not a whole NTFS drive or if it may not be read like this.
pub fn read(root: &Path, limit: u64, count: &Count) -> Option<State> {
    let letter = root.to_str()?.strip_suffix(":\\").filter(|letter| letter.len() == 1)?;
    let device = format!("\\\\.\\{letter}:");
    let drive = OpenOptions::new().read(true).custom_flags(NO_BUFFERING).open(&device).ok()?;
    let mut data = [0u64; 12];
    if !ask(&drive, VOLUME_DATA, &[], &mut data) { return None; }
    let (cluster, record) = (data[5] >> 32, data[6] & 0xffff_ffff);
    let valid = data[7];
    if record < 512 || cluster == 0 || cluster % record != 0 || PIECE % cluster != 0 { return None; }
    // What Windows still holds back is written first. Otherwise, files that were just deleted would come back.
    if let Ok(writable) = OpenOptions::new().write(true).open(&device) { let _ = writable.sync_all(); }

    let table = OpenOptions::new().access_mode(0x80).open(format!("{device}\\$MFT")).ok()?;
    let mut runs = vec![0u64; 1 << 16];
    if !ask(&table, RETRIEVAL_POINTERS, &[0], &mut runs) { return None; }
    let mut pieces = Vec::new();        // where each is on the drive, its place in the table, and its length
    let mut place = runs[1] * cluster;
    for run in runs[2..].chunks_exact(2).take((runs[0] & 0xffff_ffff) as usize) {
        let end = run[0] * cluster;
        let mut from = run[1] * cluster;
        while place < end.min(valid) {
            let length = PIECE.min(end - place);
            pieces.push((from, place, length));
            (from, place) = (from + length, place + length);
        }
    }
    if place < valid { return None; }

    let next = AtomicUsize::new(0);
    let parts: Vec<Option<Part>> = thread::scope(|scope| {
        let workers: Vec<_> = (0..4).map(|_| scope.spawn(|| {
            let (mut part, mut buffer) = (Part::default(), Buffer::new()?);
            while let Some(&(from, place, length)) = pieces.get(next.fetch_add(1, Relaxed)) {
                let bytes = &mut buffer.bytes()[..length as usize];
                if drive.seek_read(bytes, from).ok()? != bytes.len() { return None; }
                let first = (place / record) as usize;
                let used = ((valid - place) / record) as usize;     // the rest was never written, or by an earlier file system
                let infos: Vec<Info> = bytes.chunks_exact_mut(record as usize).take(used).enumerate()
                    .map(|(i, bytes)| parse(bytes, first + i, limit, &mut part).unwrap_or_default()).collect();
                count.files.fetch_add(infos.iter().filter(|info| info.kind == Kind::File).count() as u64, Relaxed);
                count.size.fetch_add(infos.iter().map(|info| info.size).sum(), Relaxed);
                part.infos.push((first, infos));
            }
            Some(part)
        })).collect();
        workers.into_iter().map(|worker| worker.join().ok().flatten()).collect()
    });
    let parts = parts.into_iter().collect::<Option<Vec<Part>>>()?;
    Some(assemble(parts, limit))
}

/// Put the records together to folders with what is in them.
fn assemble(parts: Vec<Part>, limit: u64) -> State {
    let records = parts.iter().flat_map(|part| &part.infos).map(|(first, infos)| first + infos.len()).max().unwrap_or(0);
    let mut infos = vec![Info::default(); records];
    let (mut files, mut below, mut more) = (Vec::new(), Vec::new(), Vec::new());
    for part in parts {
        for (first, found) in part.infos { infos[first..first + found.len()].copy_from_slice(&found); }
        more.extend(part.more);
        files.extend(part.names);
    }
    for (id, size, link) in more {
        let Some(info) = infos.get_mut(id) else { continue };
        if link { info.kind = Kind::Link; }
        if let (Kind::File, Some(size)) = (info.kind, size) { info.size = size; }
    }
    files.retain(|name| infos.get(name.id).is_some_and(|info| info.kind != Kind::Free)
                        && (name.id >= RESERVED || name.id == ROOT) && name.id != name.parent);
    let mut i = 0;
    while i < files.len() {
        if infos[files[i].id].kind == Kind::Folder { below.push(files.swap_remove(i)); } else { i += 1; }
    }
    below.sort_unstable_by_key(|name| name.parent);

    let mut state = State::default();
    let mut order = vec![ROOT];         // the record of every folder
    let mut place = vec![usize::MAX; records];
    if ROOT < records { place[ROOT] = 0; }
    state.folders.push(Entry::default());
    let mut id = 0;
    while id < order.len() {
        let record = order[id];
        let start = below.partition_point(|name| name.parent < record);
        for name in below[start..].iter_mut().take_while(|name| name.parent == record) {
            if place[name.id] != usize::MAX { continue; }
            place[name.id] = order.len();
            order.push(name.id);
            state.folders.push(Entry { parent: id, name: name.text.take().unwrap_or_default(), ..Entry::default() });
        }
        id += 1;
    }
    for name in files {
        let Some(&parent) = place.get(name.parent).filter(|&&place| place != usize::MAX) else { continue };
        let info = infos[name.id];
        if info.kind == Kind::Link { state.skipped += 1; continue; }
        let folder = &mut state.folders[parent];
        folder.size += info.size;
        folder.files += 1;
        folder.changed = folder.changed.max(info.changed);
        if info.size >= limit {
            let text = name.text.unwrap_or_default();
            state.large.push(Entry { parent, name: text, size: info.size, files: 1, changed: info.changed });
        }
    }
    state
}
