//! wincheck_scan tree <folder> <bytes>   What takes the space below a folder:
//!     P  files  bytes                              progress, a few times per second
//!     D  depth  bytes  files  changed  name        a folder of at least <bytes>, before what is in it
//!     F  depth  bytes  1      changed  name        a file of at least <bytes>
//!     S  skipped                                   the end, with the number of entries left out
//! wincheck_scan gpu                     Graphics memory of every process

use std::{collections::HashMap, env, fs, io::{self, BufWriter, Write}, path::{Path, PathBuf}, time::Duration,
          os::windows::fs::MetadataExt, sync::Mutex, thread};

mod gpu_counters;
const REPARSE_POINT: u32 = 0x400;
// Offline or fetched on access: the contents are in the cloud and take no space here.
const ONLINE_ONLY: u32 = 0x1000 | 0x40_0000;

struct Entry {
    parent: usize,
    name: String,
    size: u64,
    files: u64,
    changed: u64,
}

#[derive(Default)]
struct Found {
    dirs: Vec<PathBuf>,
    large: Vec<Entry>,
    size: u64,
    files: u64,
    changed: u64,
    skipped: u64,
}

#[derive(Default)]
struct State {
    queue: Vec<(PathBuf, usize)>,
    busy: usize,
    folders: Vec<Entry>,    // every folder comes after the one it is in
    large: Vec<Entry>,
    files: u64,
    size: u64,
    skipped: u64,
}

fn name(path: &Path) -> String {
    let name = path.file_name().unwrap_or_default().to_string_lossy();
    name.replace(|c: char| c.is_control(), "\u{fffd}")
}

fn read(dir: &Path, id: usize, limit: u64) -> io::Result<Found> {
    if fs::symlink_metadata(dir)?.file_attributes() & REPARSE_POINT != 0 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut found = Found::default();
    for item in fs::read_dir(dir)? {
        let Ok(entry) = item else { found.skipped += 1; continue };
        let Ok(meta) = entry.metadata() else { found.skipped += 1; continue };
        if meta.file_attributes() & REPARSE_POINT != 0 {
            found.skipped += 1;
        } else if meta.is_dir() {
            found.dirs.push(entry.path());
        } else {
            let size = if meta.file_attributes() & ONLINE_ONLY == 0 { meta.len() } else { 0 };
            let changed = meta.last_write_time();
            found.size += size;
            found.files += 1;
            found.changed = found.changed.max(changed);
            if size >= limit {
                found.large.push(Entry { parent: id, name: name(&entry.path()), size, files: 1, changed });
            }
        }
    }
    Ok(found)
}

fn work(state: &Mutex<State>, limit: u64) {
    loop {
        let mut s = state.lock().unwrap();
        let Some((dir, id)) = s.queue.pop() else {
            if s.busy == 0 { return; }
            drop(s);
            thread::sleep(Duration::from_millis(1));
            continue;
        };
        s.busy += 1;
        drop(s);
        let found = read(&dir, id, limit);
        let mut s = state.lock().unwrap();
        s.busy -= 1;
        let Ok(found) = found else { s.skipped += 1; continue };
        s.files += found.files;
        s.size += found.size;
        s.skipped += found.skipped;
        s.large.extend(found.large);
        let folder = &mut s.folders[id];
        (folder.size, folder.files, folder.changed) = (found.size, found.files, found.changed);
        for dir in found.dirs {
            let next = s.folders.len();
            s.folders.push(Entry { parent: id, name: name(&dir), size: 0, files: 0, changed: 0 });
            s.queue.push((dir, next));
        }
    }
}

fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let mode = args.next().unwrap_or_default();
    if mode == "gpu" { return gpu_counters::sample(); }
    let root = PathBuf::from(args.next().ok_or(io::ErrorKind::InvalidInput)?);
    let limit = args.next().and_then(|n| n.to_str()?.parse().ok()).ok_or(io::ErrorKind::InvalidInput)?;
    if !root.is_absolute() || mode != "tree" {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    fs::read_dir(&root)?;
    let mut out = BufWriter::new(io::stdout().lock());
    let state = Mutex::new(State {
        folders: vec![Entry { parent: 0, name: String::new(), size: 0, files: 0, changed: 0 }],
        queue: vec![(root, 0)], ..State::default()
    });
    thread::scope(|scope| -> io::Result<()> {
        let workers: Vec<_> = (0..4).map(|_| scope.spawn(|| work(&state, limit))).collect();
        for tick in 1u64.. {
            thread::sleep(Duration::from_millis(10));
            if workers.iter().all(|worker| worker.is_finished()) { break; }
            if tick % 20 == 0 {
                let (files, size) = { let s = state.lock().unwrap(); (s.files, s.size) };
                writeln!(out, "P\t{files}\t{size}")?;
                out.flush()?;
            }
        }
        Ok(())
    })?;

    let State { mut folders, large, skipped, .. } = state.into_inner().unwrap();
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
