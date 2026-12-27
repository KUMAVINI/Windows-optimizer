use std::{env, fs, io, path::{Path, PathBuf}, os::windows::fs::MetadataExt,
          sync::{Mutex, atomic::{AtomicUsize, Ordering}}, thread};

mod gpu_counters;
const REPARSE_POINT: u32 = 0x400;

#[derive(Default)]
struct Batch {
    dirs: Vec<(PathBuf, usize)>,
    files: Vec<PathBuf>,
    totals: Vec<(u64, u64)>,
    skipped: u64,
}

fn read(dir: &Path, group: usize, analyze: bool, out: &mut Batch) -> io::Result<()> {
    if fs::symlink_metadata(dir)?.file_attributes() & REPARSE_POINT != 0 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut size = 0;
    let mut count = 0;
    for item in fs::read_dir(dir)? {
        let Ok(entry) = item else { out.skipped += 1; continue };
        let Ok(meta) = entry.metadata() else { out.skipped += 1; continue };
        if meta.file_attributes() & REPARSE_POINT != 0 {
            out.skipped += 1;
        } else if meta.is_dir() {
            out.dirs.push((entry.path(), group));
        } else if analyze {
            size += meta.len();
            count += 1;
        } else if meta.len() > 0 {
            let path = entry.path();
            let ext = path.extension().and_then(|s| s.to_str()).unwrap_or("");
            if ["tmp", "log", "dmp"].iter().any(|s| ext.eq_ignore_ascii_case(s)) {
                out.files.push(path);
            }
        }
    }
    if analyze {
        out.totals[group].0 += size;
        out.totals[group].1 += count;
    }
    Ok(())
}

fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let mode = args.next().unwrap_or_default();
    if mode == "gpu" { return gpu_counters::sample(); }
    let root = args.next().ok_or(io::ErrorKind::InvalidInput)?;
    let root = Path::new(&root);
    let analyze = mode == "space";
    if !root.is_absolute() || !(analyze || mode == "temp") {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut first = Batch::default();
    first.totals.push((0, 0));
    read(root, 0, analyze, &mut first)?;
    let mut totals = vec![(String::from("현재 폴더의 파일"), 0u64, 0u64)];
    if analyze {
        for (path, index) in &mut first.dirs {
            *index = totals.len();
            totals.push((path.file_name().unwrap().to_string_lossy().into_owned(), 0, 0));
        }
    }
    let queue = Mutex::new(std::mem::take(&mut first.dirs));
    let busy = AtomicUsize::new(0);
    let mut batches = vec![first];
    thread::scope(|scope| {
        let workers: Vec<_> = (0..4).map(|_| scope.spawn(|| {
            let mut batch = Batch::default();
            if analyze { batch.totals.resize(totals.len(), (0, 0)); }
            loop {
                let mut q = queue.lock().unwrap();
                if let Some((dir, group)) = q.pop() {
                    busy.fetch_add(1, Ordering::Relaxed);
                    drop(q);
                    if read(&dir, group, analyze, &mut batch).is_err() { batch.skipped += 1; }
                    let mut q = queue.lock().unwrap();
                    q.append(&mut batch.dirs);
                    busy.fetch_sub(1, Ordering::Relaxed);
                } else if busy.load(Ordering::Relaxed) == 0 {
                    break;
                } else {
                    drop(q);
                    thread::sleep(std::time::Duration::from_millis(1));
                }
            }
            batch
        })).collect();
        for worker in workers { batches.push(worker.join().unwrap()); }
    });
    let mut skipped = 0;
    for batch in batches {
        skipped += batch.skipped;
        for (id, (size, count)) in batch.totals.into_iter().enumerate() {
            totals[id].1 += size;
            totals[id].2 += count;
        }
        for path in batch.files {
            if let Some(name) = path.to_str() { println!("F\t{name}"); } else { skipped += 1; }
        }
    }
    if analyze {
        totals.sort_unstable_by_key(|item| std::cmp::Reverse(item.1));
        for (name, size, count) in totals { println!("D\t{size}\t{count}\t{name}"); }
    }
    println!("S\t{skipped}");
    Ok(())
}
