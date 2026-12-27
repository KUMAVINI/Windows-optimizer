use std::{collections::BTreeMap, io, ptr, slice};

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Item {
    name: usize,
    status: u32,
    value: i64,
}

#[link(name = "pdh", kind = "dylib")]
extern "system" {
    fn PdhOpenQueryW(source: *const u16, data: usize, query: &mut usize) -> u32;
    fn PdhAddEnglishCounterW(query: usize, path: *const u16, data: usize, counter: &mut usize) -> u32;
    fn PdhCollectQueryData(query: usize) -> u32;
    fn PdhGetFormattedCounterArrayW(counter: usize, format: u32, bytes: &mut u32,
                                  count: &mut u32, items: *mut Item) -> u32;
    fn PdhCloseQuery(query: usize) -> u32;
}

fn collect(counter: usize, index: usize, results: &mut BTreeMap<String, [Option<i64>; 2]>) {
    const LARGE: u32 = 0x400;
    const MORE_DATA: u32 = 0x800007d2;
    let (mut bytes, mut count) = (0, 0);
    // PDH writes aligned items and their UTF-16 names to the same buffer.
    let mut items = Vec::<Item>::new();
    for _ in 0..3 {
        let buffer = if items.is_empty() { ptr::null_mut() } else { items.as_mut_ptr() };
        let status = unsafe { PdhGetFormattedCounterArrayW(counter, LARGE, &mut bytes, &mut count, buffer) };
        if status == MORE_DATA && bytes > 0 && bytes <= 32 << 20 {
            items.resize((bytes as usize).div_ceil(size_of::<Item>()), Item::default());
            continue;
        }
        if status != 0 || count as usize > items.len() { return; }
        let end = buffer as usize + items.len() * size_of::<Item>();
        for item in &items[..count as usize] {
            if item.status > 1 || item.value < 0 || item.name < buffer as usize ||
               item.name >= end || item.name % 2 != 0 { continue; }
            let limit = ((end - item.name) / 2).min(256);
            // Read only through the terminator, never through trailing structure padding.
            let name = item.name as *const u16;
            let Some(len) = (0..limit).find(|i| unsafe { *name.add(*i) == 0 }) else { continue };
            let text = String::from_utf16_lossy(unsafe { slice::from_raw_parts(name, len) });
            if text.starts_with("pid_") || text.starts_with("luid_") {
                results.entry(text).or_default()[index] = Some(item.value);
            }
        }
        return;
    }
}

pub fn sample() -> io::Result<()> {
    let mut query = 0;
    if unsafe { PdhOpenQueryW(ptr::null(), 0, &mut query) } != 0 {
        return Err(io::ErrorKind::Unsupported.into());
    }
    let mut counters = Vec::new();
    for kind in ["Adapter", "Process"] {
        for (index, field) in ["Dedicated", "Shared"].iter().enumerate() {
            let path: Vec<u16> = format!("\\GPU {kind} Memory(*)\\{field} Usage\0").encode_utf16().collect();
            let mut handle = 0;
            if unsafe { PdhAddEnglishCounterW(query, path.as_ptr(), 0, &mut handle) } == 0 {
                counters.push((handle, index));
            }
        }
    }
    let mut results = BTreeMap::new();
    if unsafe { PdhCollectQueryData(query) } == 0 {
        for (counter, index) in counters { collect(counter, index, &mut results); }
    }
    unsafe { PdhCloseQuery(query); }
    for (name, values) in results {
        if let [Some(video), Some(shared)] = values { println!("{name} {video} {shared}"); }
    }
    Ok(())
}
