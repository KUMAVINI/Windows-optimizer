use std::{env, fs, io, path::{Path, PathBuf}, os::windows::fs::MetadataExt,
          sync::{Mutex, atomic::{AtomicUsize, Ordering}}, thread};

mod gpu_counters;
const REPARSE_POINT: u32 = 0x400;
// Offline or fetched on access: the contents are in the cloud and take no space here.
const ONLINE_ONLY: u32 = 0x1000 | 0x40_0000;

#[derive(Default)]
struct Batch {
    dirs: Vec<(PathBuf, usize)>,
    totals: Vec<(u64, u64)>,
    skipped: u64,
}

fn read(dir: &Path, group: usize, out: &mut Batch) -> io::Result<()> {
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
        } else {
            if meta.file_attributes() & ONLINE_ONLY == 0 { size += meta.len(); }
            count += 1;
        }
    }
    out.totals[group].0 += size;
    out.totals[group].1 += count;
    Ok(())
}

fn main() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let mode = args.next().unwrap_or_default();
    if mode == "gpu" { return gpu_counters::sample(); }
    let root = args.next().ok_or(io::ErrorKind::InvalidInput)?;
    let root = Path::new(&root);
    if !root.is_absolute() || mode != "space" {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    let mut first = Batch::default();
    first.totals.push((0, 0));
    read(root, 0, &mut first)?;
    let mut totals = vec![(String::from("현재 폴더의 파일"), 0u64, 0u64)];
    for (path, index) in &mut first.dirs {
        *index = totals.len();
        totals.push((path.file_name().unwrap().to_string_lossy().into_owned(), 0, 0));
    }
    let queue = Mutex::new(std::mem::take(&mut first.dirs));
    let busy = AtomicUsize::new(0);
    let mut batches = vec![first];
    thread::scope(|scope| {
        let workers: Vec<_> = (0..4).map(|_| scope.spawn(|| {
            let mut batch = Batch::default();
            batch.totals.resize(totals.len(), (0, 0));
            loop {
                let mut q = queue.lock().unwrap();
                if let Some((dir, group)) = q.pop() {
                    busy.fetch_add(1, Ordering::Relaxed);
                    drop(q);
                    if read(&dir, group, &mut batch).is_err() { batch.skipped += 1; }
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
    }
    totals.sort_unstable_by_key(|item| std::cmp::Reverse(item.1));
    for (name, size, count) in totals { println!("D\t{size}\t{count}\t{name}"); }
    println!("S\t{skipped}");
    Ok(())
}
