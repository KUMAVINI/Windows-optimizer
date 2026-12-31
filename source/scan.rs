//! wincheck_scan tree <folder> <bytes>   What takes the space below a folder:
//!     P  files  bytes                              progress, a few times per second
//!     D  depth  bytes  files  changed  name        a folder of at least <bytes>, before what is in it
//!     F  depth  bytes  1      changed  name        a file of at least <bytes>
//!     S  skipped                                   the end, with the number of entries left out
//! wincheck_scan walk <folder> <bytes> [threads]   The same without the file table of the drive
//! wincheck_scan gpu                     Graphics memory of every process

use std::{collections::HashMap, env, ffi::{c_void, OsString}, fs::{self, File, OpenOptions}, io::{self, BufWriter, Write},
          os::windows::{ffi::OsStringExt, fs::{MetadataExt, OpenOptionsExt}, io::AsRawHandle}, path::{Path, PathBuf},
          sync::{atomic::{AtomicU64, Ordering::Relaxed}, Condvar, Mutex}, thread, time::Duration};

mod file_table;
mod gpu_counters;
const REPARSE_POINT: u32 = 0x400;
const FOLDER: u32 = 0x10;
// Offline or fetched on access: the contents are in the cloud and take no space here.
const ONLINE_ONLY: u32 = 0x1000 | 0x40_0000;
const FULL_DIRECTORY_INFO: u32 = 14;
const NO_FILES: i32 = 2;        // an empty drive that is not NTFS
const NO_MORE_FILES: i32 = 18;

#[link(name = "kernel32")]
extern "system" {
    fn GetFileInformationByHandleEx(file: *mut c_void, class: u32, data: *mut c_void, size: u32) -> i32;
}

#[derive(Default)]
struct Entry {
    parent: usize,
    name: String,
    size: u64,
    files: u64,
    changed: u64,
}

#[derive(Default)]
struct State {
    queue: Vec<(PathBuf, usize)>,
    busy: usize,
    folders: Vec<Entry>,    // every folder comes after the one it is in
    large: Vec<Entry>,
    skipped: u64,
}

#[derive(Default)]
struct Count {
    files: AtomicU64,
    size: AtomicU64,
}

fn clean(name: &str) -> String { name.replace(|c: char| c.is_control(), "\u{fffd}") }

struct Found {
    dirs: Vec<(PathBuf, String)>,
    large: Vec<Entry>,
    size: u64,
    files: u64,
    changed: u64,
    skipped: u64,
}

fn read(dir: &Path, id: usize, limit: u64, buffer: &mut [u64]) -> io::Result<Found> {
    // Backup semantics open a folder, and the last flag a link itself instead of what it points to.
    let handle: File = OpenOptions::new().access_mode(1).custom_flags(0x0200_0000 | 0x0020_0000).open(dir)?;
    let mut found = Found { dirs: Vec::new(), large: Vec::new(), size: 0, files: 0, changed: 0, skipped: 0 };
    loop {
        let size = size_of_val(buffer);
        if unsafe { GetFileInformationByHandleEx(handle.as_raw_handle(), FULL_DIRECTORY_INFO,
                                                 buffer.as_mut_ptr().cast(), size as u32) } == 0 {
            let error = io::Error::last_os_error();
            return if matches!(error.raw_os_error(), Some(NO_FILES | NO_MORE_FILES)) { Ok(found) } else { Err(error) };
        }
        let mut at = 0;     // in steps of eight bytes
        loop {
            let item = &buffer[at..];
            let (changed, size) = (item[3], item[5]);
            let (attributes, length) = (item[7] as u32, (item[7] >> 32) as usize);
            let units = unsafe { std::slice::from_raw_parts(item.as_ptr().cast::<u16>().add(34), (length / 2).min(item.len() * 4 - 34)) };
            if attributes & REPARSE_POINT != 0 {
                found.skipped += 1;
            } else if attributes & FOLDER != 0 {
                if units != [46] && units != [46, 46] {
                    let name = OsString::from_wide(units);
                    found.dirs.push((dir.join(&name), clean(&String::from_utf16_lossy(units))));
                }
            } else {
                let size = if attributes & ONLINE_ONLY == 0 { size } else { 0 };
                found.size += size;
                found.files += 1;
                found.changed = found.changed.max(changed);
                if size >= limit {
                    found.large.push(Entry { parent: id, name: clean(&String::from_utf16_lossy(units)), size, files: 1, changed });
                }
            }
            let next = item[0] as u32 as usize / 8;
            if next == 0 { break; }
            at += next;
        }
    }
}

fn work(state: &Mutex<State>, wake: &Condvar, limit: u64, count: &Count) {
    let mut buffer = vec![0u64; 1 << 13];
    let mut s = state.lock().unwrap();
    loop {
        let Some((dir, id)) = s.queue.pop() else {
            if s.busy == 0 { wake.notify_all(); return; }
            s = wake.wait(s).unwrap();
            continue;
        };
        s.busy += 1;
        drop(s);
        let found = read(&dir, id, limit, &mut buffer);
        s = state.lock().unwrap();
        s.busy -= 1;
        let Ok(found) = found else { s.skipped += 1; continue };
        count.files.fetch_add(found.files, Relaxed);
        count.size.fetch_add(found.size, Relaxed);
        s.skipped += found.skipped;
        s.large.extend(found.large);
        let folder = &mut s.folders[id];
        (folder.size, folder.files, folder.changed) = (found.size, found.files, found.changed);
        let new = found.dirs.len();
        for (dir, name) in found.dirs {
            let next = s.folders.len();
            s.folders.push(Entry { parent: id, name, ..Entry::default() });
            s.queue.push((dir, next));
        }
        if new > 1 { wake.notify_all(); }
    }
}

fn walk(root: PathBuf, limit: u64, count: &Count, threads: usize) -> State {
    let state = Mutex::new(State { folders: vec![Entry::default()], queue: vec![(root, 0)], ..State::default() });
    let wake = Condvar::new();
    thread::scope(|scope| for _ in 0..threads { scope.spawn(|| work(&state, &wake, limit, count)); });
    state.into_inner().unwrap()
}

fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let mode = args.next().unwrap_or_default();
    if mode == "gpu" { return gpu_counters::sample(); }
    let root = PathBuf::from(args.next().ok_or(io::ErrorKind::InvalidInput)?);
    let limit = args.next().and_then(|n| n.to_str()?.parse().ok()).ok_or(io::ErrorKind::InvalidInput)?;
    let threads = args.next().and_then(|n| n.to_str()?.parse().ok())
        .unwrap_or_else(|| thread::available_parallelism().map_or(4, |n| n.get().min(8)));
    if !root.is_absolute() || (mode != "tree" && mode != "walk") {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    if fs::symlink_metadata(&root)?.file_attributes() & REPARSE_POINT != 0 { return Err(io::ErrorKind::InvalidInput.into()); }
    fs::read_dir(&root)?;
    let mut out = BufWriter::new(io::stdout().lock());
    let count = Count::default();
    let State { mut folders, large, skipped, .. } = thread::scope(|scope| -> io::Result<State> {
        let worker = scope.spawn(|| (mode == "tree").then(|| file_table::read(&root, limit, &count)).flatten()
                                        .unwrap_or_else(|| {
            count.files.store(0, Relaxed);
            count.size.store(0, Relaxed);
            walk(root.clone(), limit, &count, threads)
        }));
        for tick in 1u64.. {
            thread::sleep(Duration::from_millis(10));
            if worker.is_finished() { break; }
            if tick % 20 == 0 {
                writeln!(out, "P\t{}\t{}", count.files.load(Relaxed), count.size.load(Relaxed))?;
                out.flush()?;
            }
        }
        worker.join().map_err(|_| io::ErrorKind::Other.into())
    })?;

    for id in (1..folders.len()).rev() {
        let (parent, size, files, changed) = (folders[id].parent, folders[id].size, folders[id].files, folders[id].changed);
        let above = &mut folders[parent];
        above.size += size;
        above.files += files;
        above.changed = above.changed.max(changed);
    }
    let mut inside: HashMap<usize, Vec<usize>> = HashMap::new();
    for id in 1..folders.len() {
        if folders[id].size >= limit { inside.entry(folders[id].parent).or_default().push(id); }
    }
    let mut files: HashMap<usize, Vec<&Entry>> = HashMap::new();
    for file in &large { files.entry(file.parent).or_default().push(file); }
    let mut line = |kind: char, depth: usize, e: &Entry|
        writeln!(out, "{kind}\t{depth}\t{}\t{}\t{}\t{}", e.size, e.files, e.changed, e.name);
    let mut pending = vec![(0, 0)];
    while let Some((id, depth)) = pending.pop() {
        line('D', depth, &folders[id])?;
        for file in files.get(&id).into_iter().flatten() { line('F', depth + 1, file)?; }
        pending.extend(inside.get(&id).into_iter().flatten().map(|&child| (child, depth + 1)));
    }
    writeln!(out, "S\t{skipped}")?;
    out.flush()
}
