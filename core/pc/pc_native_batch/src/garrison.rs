//! Same-frame enemy sampling for one verified seat of a PC garrison self battle.

use super::{i32_at, i64_at, u32_at, u64_at, MembershipError, Reader};
use std::{
    collections::{HashMap, HashSet},
    ffi::c_void,
    slice,
};

const ENEMY_LIMIT: usize = 384;
const ROSTER_LIMIT: usize = 4096;
const TILE_LIMIT: usize = 128 * 128;
const ID_LIMIT: usize = 160;
const STATS: usize = 4;
const POSITION: u32 = 1 << STATS;

#[repr(C)]
pub struct GarrisonPlan {
    pub instance: u64,
    pub type_slot: u64,
    pub singleton: u64,
    pub klass: u64,
    pub clock: u64,
    pub level: u64,
    pub frame: u32,
    pub level_offset: u32,
    pub manager_offset: u32,
    pub list_offset: u32,
    pub tile_offset: u32,
    pub id_offset: u32,
    pub hp_offset: u32,
    pub attributes_offset: u32,
    pub finish_offset: u32,
    pub position_offset: u32,
    pub cache_offset: u32,
    pub dirty_offset: u32,
}

#[repr(C)]
pub struct GarrisonTile {
    pub address: u64,
    pub local: u32,
}

#[repr(C)]
pub struct GarrisonRow {
    uid: u32,
    fields: u32,
    hp: i64,
    stats: [f64; STATS],
    x: f32,
    y: f32,
    id_length: u32,
    id: [u8; ID_LIMIT],
}

#[repr(C)]
pub struct GarrisonMetrics {
    count: usize,
    calls: usize,
}

#[repr(i32)]
#[derive(Clone, Copy)]
enum Error {
    InvalidPlan = 1,
    FrameChanged,
    Roster,
    UnitKind,
    UnitChanged,
    EnemyOverflow,
    Header,
    Area,
    Identity,
    Read,
    Identifier,
    SampleChanged,
    RosterLayout,
    RosterCount,
}

impl From<MembershipError> for Error {
    fn from(error: MembershipError) -> Self {
        match error {
            MembershipError::Read => Self::Read,
            MembershipError::Layout => Self::RosterLayout,
            MembershipError::Count => Self::RosterCount,
            MembershipError::Changed => Self::Roster,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Header {
    klass: u64,
    uid: u32,
    flags: Option<(u8, u8)>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Body {
    id: u64,
    hp: i64,
    attributes: u64,
    finish: i32,
}

fn displacement(address: u64, offset: u32) -> u64 {
    // Plans and roster addresses have already been range-checked.
    address + u64::from(offset)
}

fn valid_pointer(address: u64) -> bool {
    (0x10000..0x800000000000).contains(&address)
}

fn frame_matches(reader: &mut Reader, plan: &GarrisonPlan) -> Option<bool> {
    Some(
        reader.pointer(plan.type_slot)? == plan.klass
            && reader.pointer(plan.singleton)? == plan.instance
            && reader.pointer(plan.instance)? == plan.klass
            && reader.pointer(displacement(plan.instance, plan.level_offset))? == plan.level
            && u32_at(&reader.bytes::<4>(plan.clock)?, 0) == plan.frame,
    )
}

fn enemy_class(reader: &mut Reader, mut klass: u64) -> Option<bool> {
    let mut non_enemy = false;
    // Enemy ancestry takes priority over Character or Trap, as in the Python reader.
    for _ in 0..32 {
        let Some((kind, parent)) = classify(reader, klass) else {
            break;
        };
        match kind {
            Some(true) => return Some(true),
            Some(false) => non_enemy = true,
            None => {}
        }
        if parent == klass {
            break;
        }
        klass = parent;
    }
    non_enemy.then_some(false)
}

fn metadata_name(raw: &[u8]) -> Option<&[u8]> {
    let end = raw.iter().position(|byte| *byte == 0)?;
    raw[..end].is_ascii().then_some(&raw[..end])
}

fn classify(reader: &mut Reader, klass: u64) -> Option<(Option<bool>, u64)> {
    if !valid_pointer(klass) {
        return None;
    }
    let names = reader.bytes::<16>(klass + 0x10)?;
    let name = reader.bytes::<128>(u64_at(&names, 0))?;
    let namespace = reader.bytes::<128>(u64_at(&names, 8))?;
    let kind = match (metadata_name(&name)?, metadata_name(&namespace)?) {
        (b"Enemy", b"Torappu.Battle") => Some(true),
        (b"Character" | b"Trap", b"Torappu.Battle") => Some(false),
        _ => None,
    };
    // The parent is needed only to continue the search. Unavailable ancestry
    // above an already-verified class does not invalidate that match.
    Some((kind, reader.pointer(klass + 0x58).unwrap_or(0)))
}

fn unit_header(reader: &mut Reader, address: u64) -> Option<Header> {
    if let Some(raw) = reader.bytes::<0x26>(address) {
        return Some(Header {
            klass: u64_at(&raw, 0),
            uid: u32_at(&raw, 0x18),
            flags: Some((raw[0x24], raw[0x25])),
        });
    }
    let raw = reader.bytes::<0x1c>(address)?;
    Some(Header {
        klass: u64_at(&raw, 0),
        uid: u32_at(&raw, 0x18),
        flags: None,
    })
}

fn selected_members(
    reader: &mut Reader,
    plan: &GarrisonPlan,
    candidates: &[(u64, u32)],
    owners: &HashMap<u64, bool>,
) -> Result<Vec<(u64, u32)>, Error> {
    let mut counts = HashMap::with_capacity(candidates.len());
    for (_, uid) in candidates {
        *counts.entry(*uid).or_insert(0) += 1;
    }
    let mut active_suspects = HashSet::new();
    let mut selected = Vec::new();
    for &(address, uid) in candidates {
        let ownership = reader
            .pointer(displacement(address, plan.tile_offset))
            .and_then(|tile| owners.get(&tile));
        if ownership == Some(&true) {
            selected.push((address, uid));
        }
        let suspect_uid = uid == 0 || counts[&uid] > 1;
        if ownership.is_none() || suspect_uid {
            let finish = reader
                .bytes::<4>(displacement(address, plan.finish_offset))
                .map(|raw| i32_at(&raw, 0));
            if ownership.is_none() && matches!(finish, None | Some(0)) {
                return Err(Error::Area);
            }
            if suspect_uid {
                let finish = finish.ok_or(Error::Header)?;
                if finish == 0 && (uid == 0 || !active_suspects.insert(uid)) {
                    return Err(Error::Identity);
                }
            }
        }
    }
    Ok(selected)
}

fn body(reader: &mut Reader, plan: &GarrisonPlan, address: u64, raw: &mut [u8]) -> Option<Body> {
    let start = plan.id_offset.min(plan.hp_offset).min(plan.attributes_offset).min(plan.finish_offset);
    reader.fill(displacement(address, start), raw)?;
    let at = |offset| (offset - start) as usize;
    Some(Body {
        id: u64_at(raw, at(plan.id_offset)),
        hp: i64_at(raw, at(plan.hp_offset)),
        attributes: u64_at(raw, at(plan.attributes_offset)),
        finish: i32_at(raw, at(plan.finish_offset)),
    })
}

fn identifier(
    reader: &mut Reader,
    address: u64,
    string_classes: &mut HashMap<u64, bool>,
) -> Option<(u32, [u8; ID_LIMIT])> {
    let head = reader.bytes::<0x14>(address)?;
    let length = u32_at(&head, 0x10) as usize;
    if !(1..=ID_LIMIT).contains(&length) {
        return None;
    }
    let klass = u64_at(&head, 0);
    if !*string_classes.entry(klass).or_insert_with(|| {
        reader.class_name(klass, b"String").unwrap_or(false)
    }) {
        return None;
    }
    let mut raw = [0; ID_LIMIT * 2];
    reader.fill(address + 0x14, &mut raw[..length * 2])?;
    let mut id = [0; ID_LIMIT];
    for (byte, pair) in id.iter_mut().zip(raw[..length * 2].chunks_exact(2)) {
        if pair[1] != 0 || !(pair[0].is_ascii_alphanumeric() || b"_./-".contains(&pair[0])) {
            return None;
        }
        *byte = pair[0];
    }
    Some((length as u32, id))
}

fn attributes(
    reader: &mut Reader,
    plan: &GarrisonPlan,
    owner: u64,
    scratch: &mut [u8],
    owner_classes: &mut HashMap<u64, bool>,
    array_classes: &mut HashMap<u64, bool>,
) -> Option<(u32, [f64; STATS])> {
    reader.fill(owner, scratch)?;
    let klass = u64_at(scratch, 0);
    if !*owner_classes.entry(klass).or_insert_with(|| {
        reader.class_name(klass, b"Attributes").unwrap_or(false)
    }) {
        return None;
    }
    let cache = u64_at(scratch, plan.cache_offset as usize);
    let dirty = u64_at(scratch, plan.dirty_offset as usize);
    let raw = reader.bytes::<{ 0x20 + STATS * 0x28 }>(cache)?;
    let klass = u64_at(&raw, 0);
    if u64_at(&raw, 0x10) != 0
        || !(STATS as u64..=256).contains(&u64_at(&raw, 0x18))
        || !*array_classes.entry(klass).or_insert_with(|| {
            reader.class_name(klass, b"ObscuredFP[]").unwrap_or(false)
        })
    {
        return None;
    }
    reader.fill(owner, scratch)?;
    if u64_at(scratch, plan.cache_offset as usize) != cache
        || !*owner_classes.entry(u64_at(scratch, 0)).or_insert_with(|| {
            reader.class_name(u64_at(scratch, 0), b"Attributes").unwrap_or(false)
        })
    {
        return None;
    }
    let dirty = dirty | u64_at(scratch, plan.dirty_offset as usize);
    let mut stats = [0.; STATS];
    let mut fields = 0;
    for (index, stat) in stats.iter_mut().enumerate() {
        let offset = 0x20 + index * 0x28;
        let key = u64_at(&raw, offset);
        if key != 0 && raw[offset + 16] == 1 && dirty & (1 << index) == 0 {
            *stat = (key ^ u64_at(&raw, offset + 8)) as i64 as f64 / 4294967296.0;
            fields |= 1 << index;
        }
    }
    Some((fields, stats))
}

fn capture(
    reader: &mut Reader,
    plan: &GarrisonPlan,
    owners: &HashMap<u64, bool>,
    output: &mut [GarrisonRow],
) -> Result<usize, Error> {
    if frame_matches(reader, plan) != Some(true) {
        return Err(Error::FrameChanged);
    }
    let membership = |reader: &mut Reader| {
        reader.membership_for(plan.instance, plan.manager_offset, plan.list_offset, ROSTER_LIMIT)
    };
    let roster = membership(reader)?;
    let mut classes = HashMap::new();
    let mut headers = Vec::with_capacity(roster.2.len());
    let mut candidates = Vec::new();
    let mut enemies = 0;
    for &address in &roster.2 {
        let mut header = unit_header(reader, address).ok_or(Error::UnitKind)?;
        let is_enemy = *classes
            .entry(header.klass)
            .or_insert_with(|| enemy_class(reader, header.klass))
            .as_ref()
            .ok_or(Error::UnitKind)?;
        if is_enemy {
            enemies += 1;
            if enemies > ENEMY_LIMIT {
                return Err(Error::EnemyOverflow);
            }
            if header.flags.ok_or(Error::Header)? == (1, 1) {
                candidates.push((address, header.uid));
            }
        } else {
            header.flags = None;
        }
        headers.push(header);
    }
    let selected = selected_members(reader, plan, &candidates, owners)?;
    let start = plan.id_offset.min(plan.hp_offset).min(plan.attributes_offset).min(plan.finish_offset);
    let end = (plan.id_offset + 8)
        .max(plan.hp_offset + 8)
        .max(plan.attributes_offset + 8)
        .max(plan.finish_offset + 4);
    let mut body_bytes = vec![0; (end - start) as usize];
    let mut bodies = Vec::with_capacity(selected.len());
    for &(address, _) in &selected {
        bodies.push(body(reader, plan, address, &mut body_bytes).ok_or(Error::Read)?);
    }
    let mut attributes_bytes = vec![0; (plan.cache_offset.max(plan.dirty_offset) + 8) as usize];
    let mut ids = HashMap::new();
    let mut stats_cache = HashMap::new();
    let mut string_classes = HashMap::new();
    let mut owner_classes = HashMap::new();
    let mut array_classes = HashMap::new();
    let mut count = 0;
    for (&(address, uid), body) in selected.iter().zip(&bodies) {
        if body.finish != 0 {
            continue;
        }
        let (id_length, id) = *ids
            .entry(body.id)
            .or_insert_with(|| identifier(reader, body.id, &mut string_classes))
            .as_ref()
            .ok_or(Error::Identifier)?;
        let (mut fields, stats) = *stats_cache.entry(body.attributes).or_insert_with(|| {
            attributes(reader, plan, body.attributes, &mut attributes_bytes, &mut owner_classes, &mut array_classes)
                .unwrap_or((0, [0.; STATS]))
        });
        let mut x = 0.;
        let mut y = 0.;
        if let Some(raw) = reader.bytes::<8>(displacement(address, plan.position_offset)) {
            let point = (f32::from_bits(u32_at(&raw, 0)), f32::from_bits(u32_at(&raw, 4)));
            if point.0.abs() < 1000. && point.1.abs() < 1000. {
                (x, y) = point;
                fields |= POSITION;
            }
        }
        output[count] = GarrisonRow { uid, fields, hp: body.hp, stats, x, y, id_length, id };
        count += 1;
    }
    if selected_members(reader, plan, &candidates, owners)? != selected {
        return Err(Error::SampleChanged);
    }
    for (&(address, _), previous) in selected.iter().zip(&bodies) {
        if body(reader, plan, address, &mut body_bytes).as_ref() != Some(previous) {
            return Err(Error::SampleChanged);
        }
    }
    for (&address, previous) in roster.2.iter().zip(&headers) {
        let mut next = unit_header(reader, address).ok_or(Error::UnitChanged)?;
        if previous.flags.is_none() {
            next.flags = None;
        }
        if &next != previous {
            return Err(Error::UnitChanged);
        }
    }
    if membership(reader)? != roster {
        return Err(Error::Roster);
    }
    if frame_matches(reader, plan) != Some(true) {
        return Err(Error::FrameChanged);
    }
    Ok(count)
}

/// Read from a borrowed process handle and publish rows only for a verified frame.
///
/// The caller keeps the plan, ownership table and nonoverlapping buffers alive
/// until this call completes. The backing layout must match the profiled build.
#[no_mangle]
pub unsafe extern "C" fn pc_read_garrison_enemies_v1(
    process: *mut c_void,
    plan: *const GarrisonPlan,
    tiles: *const GarrisonTile,
    tile_count: usize,
    metrics: *mut GarrisonMetrics,
    output: *mut GarrisonRow,
    capacity: usize,
) -> i32 {
    if process.is_null() || plan.is_null() || tiles.is_null() || metrics.is_null() || output.is_null()
        || !(1..=TILE_LIMIT).contains(&tile_count) || capacity != ENEMY_LIMIT
    {
        return Error::InvalidPlan as i32;
    }
    let plan = &*plan;
    let pointers = [plan.instance, plan.type_slot, plan.singleton, plan.klass, plan.clock, plan.level];
    let offsets = [
        plan.level_offset, plan.manager_offset, plan.list_offset, plan.tile_offset, plan.id_offset,
        plan.hp_offset, plan.attributes_offset, plan.finish_offset, plan.position_offset,
        plan.cache_offset, plan.dirty_offset,
    ];
    if !pointers.into_iter().all(valid_pointer) || offsets.iter().any(|offset| !(0x10..=0x1000).contains(offset)) {
        return Error::InvalidPlan as i32;
    }
    let mut owners = HashMap::with_capacity(tile_count);
    for tile in slice::from_raw_parts(tiles, tile_count) {
        if !valid_pointer(tile.address) || tile.local > 1
            || owners.insert(tile.address, tile.local == 1).is_some()
        {
            return Error::InvalidPlan as i32;
        }
    }
    if !owners.values().any(|local| *local) {
        return Error::InvalidPlan as i32;
    }
    let mut reader = Reader { process, calls: 0 };
    let mut result = capture(&mut reader, plan, &owners, slice::from_raw_parts_mut(output, capacity));
    if result.is_err() && frame_matches(&mut reader, plan) != Some(true) {
        result = Err(Error::FrameChanged);
    }
    *metrics = GarrisonMetrics { count: result.as_ref().copied().unwrap_or(0), calls: reader.calls };
    result.err().map_or(0, |error| error as i32)
}
