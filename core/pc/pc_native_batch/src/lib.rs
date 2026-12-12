#![cfg(windows)]

use std::{ffi::c_void, slice};
mod chain;
mod roster;

const MAX_REQUESTS: usize = 128;
const MAX_BYTES: usize = 4 * 1024 * 1024;
const INVALID: usize = usize::MAX;

#[repr(C)]
pub struct Request {
    address: u64,
    size: u32,
    destination: u32,
}

#[repr(C)]
pub struct Field {
    offset: u32,
    width: u32,
}

#[link(name = "kernel32")]
extern "system" {
    fn ReadProcessMemory(
        process: *mut c_void,
        address: *const c_void,
        buffer: *mut c_void,
        size: usize,
        transferred: *mut usize,
    ) -> i32;
}

fn read(process: *mut c_void, address: u64, output: &mut [u8]) -> bool {
    let mut size = 0;
    let ok = unsafe {
        ReadProcessMemory(
            process,
            address as *const c_void,
            output.as_mut_ptr().cast(),
            output.len(),
            &mut size,
        )
    };
    ok != 0 && size == output.len()
}

fn copy_fields(source: &[u8], destination: &mut [u8], fields: &[Field]) {
    if fields.is_empty() {
        destination.copy_from_slice(source);
        return;
    }
    for (field, lane) in fields.iter().zip(destination.chunks_exact_mut(8)) {
        let offset = field.offset as usize;
        let width = field.width as usize;
        lane[..width].copy_from_slice(&source[offset..offset + width]);
    }
}

/// Borrow one already authorized handle and perform bounded exact reads.
///
/// The owner guarantees the lifetime of the handle and of all FFI buffers.
/// The caller supplies disjoint output slots and zero-initialized status bytes.
#[no_mangle]
pub unsafe extern "C" fn pc_read_batch(
    process: *mut c_void,
    requests: *const Request,
    request_count: usize,
    fields: *const Field,
    field_count: usize,
    output: *mut u8,
    output_size: usize,
    statuses: *mut u8,
) -> usize {
    if process.is_null()
        || requests.is_null()
        || output.is_null()
        || statuses.is_null()
        || !(1..=MAX_REQUESTS).contains(&request_count)
        || field_count > 256
        || (field_count != 0 && fields.is_null())
        || !(1..=MAX_BYTES).contains(&output_size)
    {
        return INVALID;
    }
    let requests = slice::from_raw_parts(requests, request_count);
    let fields = if field_count == 0 {
        &[]
    } else {
        slice::from_raw_parts(fields, field_count)
    };
    let output = slice::from_raw_parts_mut(output, output_size);
    let statuses = slice::from_raw_parts_mut(statuses, request_count);
    let output_width = |request: &Request| {
        if fields.is_empty() { request.size as usize } else { field_count * 8 }
    };
    for request in requests {
        let size = request.size as usize;
        if request.address == 0
            || !(1..=MAX_BYTES).contains(&size)
            || request.address.checked_add(size as u64).is_none()
            || request.destination as usize + output_width(request) > output_size
            || fields.iter().any(|field| {
                !matches!(field.width, 1 | 4 | 8) || field.offset as usize + field.width as usize > size
            })
        {
            return INVALID;
        }
    }

    let mut indices = [0usize; MAX_REQUESTS];
    let order = &mut indices[..request_count];
    for (index, slot) in order.iter_mut().enumerate() {
        *slot = index;
    }
    order.sort_unstable_by_key(|&index| (requests[index].address, requests[index].size, index));
    let mut buffer = Vec::new();
    let mut calls = 0;
    let mut start = 0;
    while start < request_count {
        let first = &requests[order[start]];
        let address = first.address;
        let mut end = address + u64::from(first.size);
        let mut stop = start + 1;
        while stop < request_count {
            let next = &requests[order[stop]];
            let next_end = end.max(next.address + u64::from(next.size));
            if next.address > end.saturating_add(32) || address >> 12 != (next_end - 1) >> 12 {
                break;
            }
            end = next_end;
            stop += 1;
        }
        buffer.resize((end - address) as usize, 0);
        calls += 1;
        let combined = read(process, address, &mut buffer);
        for &index in &order[start..stop] {
            let request = &requests[index];
            let width = request.size as usize;
            let target = request.destination as usize;
            let destination = &mut output[target..target + output_width(request)];
            if combined {
                let offset = (request.address - address) as usize;
                copy_fields(&buffer[offset..offset + width], destination, fields);
                statuses[index] = 1;
            } else if stop - start > 1 {
                calls += 1;
                if read(process, request.address, &mut buffer[..width]) {
                    copy_fields(&buffer[..width], destination, fields);
                    statuses[index] = 1;
                }
            }
        }
        start = stop;
    }
    calls
}
