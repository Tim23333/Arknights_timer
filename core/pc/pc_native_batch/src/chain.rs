use super::{pc_read_batch, Request, INVALID, MAX_BYTES, MAX_REQUESTS};
use std::{ffi::c_void, ptr, slice};

const MAX_OPERATIONS: usize = 8192;

#[repr(C)]
pub struct Operation {
    address: u64,
    kind: u32,
    reference: u32,
    pointer_offset: u32,
    argument: u32,
    size: u32,
    destination: u32,
}

fn scalar<const N: usize>(data: &[u8], offset: u32) -> Option<[u8; N]> {
    let offset = offset as usize;
    data.get(offset..offset.checked_add(N)?)?.try_into().ok()
}

struct Pending {
    index: usize,
    address: u64,
    size: u32,
}

fn scatter(process: *mut c_void, reads: &[Pending], mut accept: impl FnMut(usize, &[u8])) -> usize {
    let mut requests = Vec::new();
    let mut buffer = Vec::new();
    let mut statuses = [0u8; MAX_REQUESTS];
    let mut calls = 0;
    for chunk in reads.chunks(MAX_REQUESTS) {
        requests.clear();
        let mut end = 0;
        for read in chunk {
            requests.push(Request { address: read.address, size: read.size, destination: end });
            end += read.size;
        }
        buffer.resize(end as usize, 0);
        statuses.fill(0);
        let count = unsafe {
            pc_read_batch(process, requests.as_ptr(), chunk.len(), ptr::null(), 0,
                buffer.as_mut_ptr(), buffer.len(), statuses.as_mut_ptr())
        };
        if count == INVALID {
            return INVALID;
        }
        calls += count;
        for ((read, request), &ok) in chunk.iter().zip(&requests).zip(&statuses) {
            if ok != 0 {
                let start = request.destination as usize;
                accept(read.index, &buffer[start..start + read.size as usize]);
            }
        }
    }
    calls
}

/// Execute the decoder's ordered pointer reads, retaining independent rereads.
/// A failed read leaves the corresponding slot absent, as in the Python walk.
#[no_mangle]
pub unsafe extern "C" fn pc_execute_chain(
    process: *mut c_void,
    operations: *const Operation,
    count: usize,
    output: *mut u8,
    output_size: usize,
    statuses: *mut u8,
) -> usize {
    if process.is_null() || operations.is_null() || output.is_null() || statuses.is_null()
        || !(1..=MAX_OPERATIONS).contains(&count) || !(1..=MAX_BYTES).contains(&output_size)
    {
        return INVALID;
    }
    let operations = slice::from_raw_parts(operations, count);
    let output = slice::from_raw_parts_mut(output, output_size);
    let statuses = slice::from_raw_parts_mut(statuses, count);
    let mut expected = 0;
    let mut depths = Vec::with_capacity(count);
    let mut stages: Vec<Vec<usize>> = Vec::new();
    for (index, op) in operations.iter().enumerate() {
        if op.kind > 2 || op.size == 0 || op.destination as usize != expected
            || (op.kind != 0 && op.reference as usize >= index) || (op.kind == 2 && op.size != 8)
        {
            return INVALID;
        }
        expected = match expected.checked_add(op.size as usize) {
            Some(end) if end <= output_size => end,
            _ => return INVALID,
        };
        let depth = if op.kind == 0 { 0 } else { depths[op.reference as usize] + 1 };
        if depth == stages.len() {
            stages.push(Vec::new());
        }
        stages[depth].push(index);
        depths.push(depth);
    }
    let mut calls = 0;
    let mut pending = Vec::new();
    let mut capacities = Vec::new();
    let mut items = vec![0; count];
    let in_user_space = |address| (0x10000..0x800000000000).contains(&address);
    for stage in stages {
        pending.clear();
        capacities.clear();
        for index in stage {
            let op = &operations[index];
            let address = if op.kind == 0 {
                op.address
            } else {
                let parent_index = op.reference as usize;
                let parent = &operations[parent_index];
                if statuses[parent_index] == 0 {
                    continue;
                }
                let start = parent.destination as usize;
                let raw = &output[start..start + parent.size as usize];
                let Some(pointer) = scalar(raw, op.pointer_offset).map(u64::from_le_bytes) else {
                    return INVALID;
                };
                if !in_user_space(pointer) {
                    continue;
                }
                if op.kind == 2 {
                    let Some(item) = scalar(raw, op.argument).map(i32::from_le_bytes) else {
                        return INVALID;
                    };
                    items[index] = item;
                    let address = pointer + 0x18;
                    if in_user_space(address) {
                        capacities.push(Pending { index, address, size: 8 });
                    }
                    continue;
                }
                pointer + u64::from(op.argument)
            };
            if in_user_space(address) {
                pending.push(Pending { index, address, size: op.size });
            }
        }
        let count = scatter(process, &capacities, |index, raw| {
            let length = u64::from_le_bytes(raw.try_into().unwrap());
            let item = items[index];
            if length <= 4096 && item >= 0 && (item as u64) < length {
                let header = &operations[operations[index].reference as usize];
                let start = header.destination as usize + operations[index].pointer_offset as usize;
                let pointer = u64::from_le_bytes(output[start..start + 8].try_into().unwrap());
                let address = pointer + 0x20 + item as u64 * 8;
                if in_user_space(address) {
                    pending.push(Pending { index, address, size: 8 });
                }
            }
        });
        if count == INVALID { return INVALID; }
        calls += count;
        let count = scatter(process, &pending, |index, raw| {
            let start = operations[index].destination as usize;
            output[start..start + raw.len()].copy_from_slice(raw);
            statuses[index] = 1;
        });
        if count == INVALID { return INVALID; }
        calls += count;
    }
    calls
}
