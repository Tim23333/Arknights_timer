use super::read;
use std::{collections::HashMap, ffi::c_void, slice};

#[path = "garrison.rs"]
mod garrison;

const CAP: usize = 256;
const NAME_CAP: usize = 256;
const NONE: u32 = u32::MAX;
const HP: u32 = 1;
const ES: u32 = 2;
const POS: u32 = 4;
const LIFE: u32 = 8;
const MAX_HP: u32 = 16;

#[repr(C)]
pub struct RosterPlan {
    type_slot: u64,
    singleton: u64,
    klass: u64,
    clock: u64,
    instance: u64,
    level: u64,
    level_klass: u64,
    level_text: u64,
    level_length: u32,
    level_offset: u32,
    level_string_offset: u32,
    state_offset: u32,
    speed_offset: u32,
    manager_offset: u32,
    enemy_list_offset: u32,
    id_offset: u32,
    respawn_offset: u32,
    hp_offset: u32,
    es_offset: u32,
    position_offset: u32,
    life_offset: u32,
    attributes_offset: u32,
    cached_attributes_offset: u32,
}

#[repr(C)]
pub struct RosterClock {
    frame: u32,
    state: i32,
    speed: i32,
    log_time: f32,
    fixed_time: i64,
    count: usize,
    calls: usize,
    started_frame: u32,
}

#[repr(C)]
pub struct RosterRow {
    address: u64,
    uid: u32,
    respawns: i32,
    hp: i64,
    es: i64,
    max_hp: f64,
    x: f32,
    y: f32,
    finish: i32,
    fields: u32,
    name_length: u32,
    name: [u16; NAME_CAP],
}

struct Reader {
    process: *mut c_void,
    calls: usize,
}

enum MembershipError {
    Read,
    Layout,
    Count,
    Changed,
}

impl Reader {
    fn fill(&mut self, address: u64, output: &mut [u8]) -> Option<()> {
        if !(0x10000..0x800000000000).contains(&address) {
            return None;
        }
        self.calls += 1;
        read(self.process, address, output).then_some(())
    }

    fn bytes<const N: usize>(&mut self, address: u64) -> Option<[u8; N]> {
        let mut raw = [0; N];
        self.fill(address, &mut raw)?;
        Some(raw)
    }

    fn pointer(&mut self, address: u64) -> Option<u64> {
        Some(u64::from_le_bytes(self.bytes(address)?))
    }

    fn class_name(&mut self, klass: u64, expected: &[u8]) -> Option<bool> {
        let address = self.pointer(klass.checked_add(0x10)?)?;
        let mut name = [0; 128];
        self.fill(address, &mut name[..expected.len() + 1])?;
        Some(name[..expected.len()] == *expected && name[expected.len()] == 0)
    }

    fn battle_class(&mut self, klass: u64) -> Option<bool> {
        let address = self.pointer(klass.checked_add(0x18)?)?;
        Some(self.bytes::<15>(address)? == *b"Torappu.Battle\0")
    }

    fn enemy_or_trap(&mut self, mut klass: u64) -> Option<bool> {
        for _ in 0..32 {
            if (self.class_name(klass, b"Enemy")? || self.class_name(klass, b"Trap")?)
                && self.battle_class(klass)?
            {
                return self.class_name(klass, b"Enemy");
            }
            let parent = self.pointer(klass.checked_add(0x58)?)?;
            if parent == 0 || parent == klass {
                return None;
            }
            klass = parent;
        }
        None
    }

    fn fence(&mut self, plan: &RosterPlan, level_text: &[u8]) -> Option<RosterClock> {
        if self.pointer(plan.type_slot)? != plan.klass
            || self.pointer(plan.singleton)? != plan.instance
            || self.pointer(plan.instance)? != plan.klass
            || self.pointer(plan.instance + u64::from(plan.level_offset))? != plan.level
            || self.pointer(plan.level)? != plan.level_klass
            || self.pointer(plan.level + u64::from(plan.level_string_offset))? != plan.level_text
        {
            return None;
        }
        let len = usize::try_from(plan.level_length).ok()?;
        let mut text = [0; 260];
        self.fill(plan.level_text + 0x10, &mut text[..4 + len])?;
        if u32_at(&text, 0) as usize * 2 != len || &text[4..4 + len] != level_text {
            return None;
        }
        let state = i32_at(&self.bytes::<4>(plan.instance + u64::from(plan.state_offset))?, 0);
        let speed = if plan.speed_offset != NONE {
            i32_at(&self.bytes::<4>(plan.instance + u64::from(plan.speed_offset))?, 0)
        } else {
            -1
        };
        let raw = self.bytes::<24>(plan.clock)?;
        let fixed_time = i64_at(&raw, 4);
        let log_time = f32::from_bits(u32_at(&raw, 20));
        if !(1..=3).contains(&state) || (plan.speed_offset != NONE && !(0..=3).contains(&speed))
            || fixed_time < 0 || !log_time.is_finite() || log_time < 0.0
        {
            return None;
        }
        Some(RosterClock {
            frame: u32_at(&raw, 0), state, speed, fixed_time, log_time, count: 0, calls: 0,
            started_frame: u32_at(&raw, 0),
        })
    }

    fn membership(&mut self, plan: &RosterPlan) -> Option<(u64, u64, Vec<u64>)> {
        self.membership_for(plan.instance, plan.manager_offset, plan.enemy_list_offset, CAP).ok()
    }

    fn membership_for(
        &mut self, instance: u64, manager_offset: u32, list_offset: u32, limit: usize,
    ) -> Result<(u64, u64, Vec<u64>), MembershipError> {
        let manager = self.pointer(instance + u64::from(manager_offset)).ok_or(MembershipError::Read)?;
        let manager_class = self.pointer(manager).ok_or(MembershipError::Layout)?;
        if self.class_name(manager_class, b"UnitManager") != Some(true) {
            return Err(MembershipError::Layout);
        }
        let container = self.pointer(manager + u64::from(list_offset)).ok_or(MembershipError::Read)?;
        let container_class = self.pointer(container).ok_or(MembershipError::Layout)?;
        if self.class_name(container_class, b"UnorderedArray`1") != Some(true) {
            return Err(MembershipError::Layout);
        }
        let head = self.bytes::<20>(container + 0x10).ok_or(MembershipError::Read)?;
        let array = u64_at(&head, 0);
        let count = u32_at(&head, 16) as usize;
        let capacity = if array == 0 { 0 } else {
            self.pointer(array.checked_add(0x18).ok_or(MembershipError::Read)?).ok_or(MembershipError::Read)?
        };
        if count > limit || count as u64 > capacity {
            return Err(MembershipError::Count);
        }
        let mut raw = vec![0; count * 8];
        if count != 0 {
            self.fill(array.checked_add(0x20).ok_or(MembershipError::Read)?, &mut raw)
                .ok_or(MembershipError::Read)?;
        }
        let after = self.bytes::<20>(container + 0x10).ok_or(MembershipError::Read)?;
        if (array, count) != (u64_at(&after, 0), u32_at(&after, 16) as usize) {
            return Err(MembershipError::Changed);
        }
        Ok((manager, container, raw.chunks_exact(8).map(|chunk| u64_at(chunk, 0)).collect()))
    }

    fn label(&mut self, pointer: u64) -> Option<Vec<u16>> {
        let head = self.bytes::<20>(pointer)?;
        let length = u32_at(&head, 0x10) as usize;
        if !(1..=NAME_CAP).contains(&length) || !self.class_name(u64_at(&head, 0), b"String")? {
            return None;
        }
        let mut raw = vec![0; length * 2];
        self.fill(pointer + 0x14, &mut raw)?;
        let value: Vec<u16> = raw.chunks_exact(2).map(|pair| u16::from_le_bytes([pair[0], pair[1]])).collect();
        String::from_utf16(&value).ok()?;
        Some(value)
    }

    fn max_hp(&mut self, pointer: u64, plan: &RosterPlan) -> Option<f64> {
        let class = self.pointer(pointer)?;
        if !self.class_name(class, b"Attributes")? {
            return None;
        }
        let array = self.pointer(pointer + u64::from(plan.cached_attributes_offset))?;
        let data = self.bytes::<0x48>(array)?;
        if !(1..=256).contains(&u64_at(&data, 0x18))
            || !self.class_name(u64_at(&data, 0), b"ObscuredFP[]")?
        {
            return None;
        }
        let key = u64_at(&data, 0x20);
        (key != 0 && data[0x30] == 1).then(|| ((key ^ u64_at(&data, 0x28)) as i64) as f64 / 4294967296.0)
    }
}

fn u64_at(data: &[u8], offset: usize) -> u64 { u64::from_le_bytes(data[offset..offset + 8].try_into().unwrap()) }
fn i64_at(data: &[u8], offset: usize) -> i64 { u64_at(data, offset) as i64 }
fn u32_at(data: &[u8], offset: usize) -> u32 { u32::from_le_bytes(data[offset..offset + 4].try_into().unwrap()) }
fn i32_at(data: &[u8], offset: usize) -> i32 { u32_at(data, offset) as i32 }

#[repr(C)]
#[derive(Default, PartialEq, Eq)]
pub struct BuffMembership {
    owner: u64,
    double: u64,
    list: u64,
    array: u64,
    count: u32,
    version: u32,
}

fn buff_membership(reader: &mut Reader, entity: u64, container_offset: u32, buffs_offset: u32)
    -> Option<BuffMembership>
{
    let mut result = BuffMembership { owner: reader.pointer(entity + u64::from(container_offset))?, ..Default::default() };
    if result.owner == 0 { return Some(result); }
    let klass = reader.pointer(result.owner)?;
    if !reader.class_name(klass, b"BuffContainer")? || reader.pointer(result.owner + 0x10)? != entity {
        return None;
    }
    result.double = reader.pointer(result.owner + u64::from(buffs_offset))?;
    if result.double == 0 { return Some(result); }
    let klass = reader.pointer(result.double)?;
    if !reader.class_name(klass, b"SortedDoubleBufferedBuffList")? { return None; }
    result.list = reader.pointer(result.double + 0x10)?;
    if result.list == 0 { return Some(result); }
    let raw = reader.bytes::<32>(result.list)?;
    if !reader.class_name(u64_at(&raw, 0), b"List`1")? { return None; }
    result.array = u64_at(&raw, 0x10);
    result.count = u32_at(&raw, 0x18);
    result.version = u32_at(&raw, 0x1c);
    let capacity = if result.array == 0 { 0 } else { reader.pointer(result.array + 0x18)? };
    (result.count <= 512 && u64::from(result.count) <= capacity).then_some(result)
}

/// Read a single, already verified entity's active Buff membership.
#[no_mangle]
pub unsafe extern "C" fn pc_read_buff_membership(
    process: *mut c_void, entity: u64, container_offset: u32, buffs_offset: u32,
    head: *mut BuffMembership, entries: *mut u64, capacity: usize, calls: *mut usize,
) -> i32 {
    if process.is_null() || head.is_null() || entries.is_null() || calls.is_null()
        || !(0x10000..0x800000000000).contains(&entity) || container_offset > 8192 || buffs_offset > 8192 || capacity > 512
    {
        return 1;
    }
    let mut reader = Reader { process, calls: 0 };
    let result = (|| {
        let before = buff_membership(&mut reader, entity, container_offset, buffs_offset)?;
        let count = before.count as usize;
        if count > capacity { return None; }
        if count > 0 {
            let mut items = vec![0; count * 16];
            reader.fill(before.array + 0x20, &mut items)?;
            for (index, entry) in items.chunks_exact(16).enumerate() {
                *entries.add(index) = u64_at(entry, 0);
            }
        }
        if before != buff_membership(&mut reader, entity, container_offset, buffs_offset)? {
            return None;
        }
        *head = before;
        Some(())
    })();
    *calls = reader.calls;
    if result.is_some() { 0 } else { 1 }
}

fn capture(reader: &mut Reader, plan: &RosterPlan, text: &[u8], last: i64, output: &mut [RosterRow]) -> Option<(i32, RosterClock)> {
    let check = reader.fence(plan, text)?;
    if i64::from(check.frame) <= last {
        return Some((1, check));
    }
    let membership = reader.membership(plan)?;
    let mut identities = Vec::with_capacity(membership.2.len());
    let mut kinds = HashMap::new();
    let mut labels = HashMap::new();
    let mut maxima = HashMap::new();
    let bounds = [(plan.id_offset, 8), (plan.respawn_offset, 4), (plan.hp_offset, 8),
        (plan.es_offset, 8), (plan.position_offset, 8), (plan.life_offset, 4), (plan.attributes_offset, 8)];
    let first = bounds.iter().map(|(offset, _)| *offset).min()? as usize;
    let last_byte = bounds.iter().filter(|(offset, _)| *offset != NONE).map(|(offset, size)| offset + size).max()? as usize;
    let mut data = vec![0; last_byte - first];
    let index = |offset: u32| offset as usize - first;
    let mut count = 0;
    for &address in &membership.2 {
        let header = reader.bytes::<0x1c>(address)?;
        let klass = u64_at(&header, 0);
        let uid = u32_at(&header, 0x18);
        identities.push((klass, uid));
        let enemy = if let Some(enemy) = kinds.get(&klass) {
            *enemy
        } else {
            let enemy = reader.enemy_or_trap(klass)?;
            kinds.insert(klass, enemy);
            enemy
        };
        if !enemy { continue; }
        let row = output.get_mut(count)?;
        reader.fill(address + first as u64, &mut data)?;
        let id = u64_at(&data, index(plan.id_offset));
        let label = match labels.entry(id) {
            std::collections::hash_map::Entry::Occupied(value) => value.into_mut(),
            std::collections::hash_map::Entry::Vacant(value) => value.insert(reader.label(id)?),
        };
        row.address = address;
        row.uid = uid;
        row.respawns = i32_at(&data, index(plan.respawn_offset));
        row.name_length = label.len() as u32;
        row.name[..label.len()].copy_from_slice(label);
        row.fields = 0;
        if plan.hp_offset != NONE {
            row.hp = i64_at(&data, index(plan.hp_offset));
            row.fields |= HP;
        }
        if plan.es_offset != NONE {
            row.es = i64_at(&data, index(plan.es_offset));
            row.fields |= ES;
        }
        if plan.position_offset != NONE {
            let offset = index(plan.position_offset);
            row.x = f32::from_bits(u32_at(&data, offset));
            row.y = f32::from_bits(u32_at(&data, offset + 4));
            if row.x.is_finite() && row.y.is_finite() { row.fields |= POS; }
        }
        if plan.life_offset != NONE {
            row.finish = i32_at(&data, index(plan.life_offset));
            row.fields |= LIFE;
        }
        if plan.attributes_offset != NONE {
            let address = u64_at(&data, index(plan.attributes_offset));
            if let Some(value) = *maxima.entry(address).or_insert_with(|| reader.max_hp(address, plan)) {
                row.max_hp = value;
                row.fields |= MAX_HP;
            }
        }
        count += 1;
    }
    for (&address, &(klass, uid)) in membership.2.iter().zip(&identities) {
        let header = reader.bytes::<0x1c>(address)?;
        if (klass, uid) != (u64_at(&header, 0), u32_at(&header, 0x18)) {
            return None;
        }
    }
    let end_membership = reader.membership(plan)?;
    let mut end = reader.fence(plan, text)?;
    end.started_frame = check.frame;
    if membership != end_membership || (check.frame, check.state, check.speed) != (end.frame, end.state, end.speed) {
        return Some((2, end));
    }
    end.count = count;
    Some((0, end))
}

/// Capture the read-only roster on one native thread, with checked ownership
/// and a frame fence bracketing the whole transaction.
#[no_mangle]
pub unsafe extern "C" fn pc_read_enemy_roster_v2(
    process: *mut c_void, plan: *const RosterPlan, level_text: *const u8, last: i64,
    clock: *mut RosterClock, output: *mut RosterRow, capacity: usize,
) -> i32 {
    if process.is_null() || plan.is_null() || level_text.is_null() || clock.is_null()
        || output.is_null() || !(1..=CAP).contains(&capacity) {
        return 3;
    }
    let plan = &*plan;
    let offsets = [plan.level_offset, plan.level_string_offset, plan.state_offset, plan.speed_offset,
        plan.manager_offset, plan.enemy_list_offset, plan.id_offset, plan.respawn_offset, plan.hp_offset,
        plan.es_offset, plan.position_offset, plan.life_offset, plan.attributes_offset, plan.cached_attributes_offset];
    if !(2..=256).contains(&plan.level_length) || plan.level_length % 2 != 0
        || offsets.iter().any(|&offset| offset > 8192 && offset != NONE)
        || plan.id_offset == NONE || plan.respawn_offset == NONE {
        return 3;
    }
    let mut reader = Reader { process, calls: 0 };
    if let Some((status, mut result)) = capture(&mut reader, plan,
        slice::from_raw_parts(level_text, plan.level_length as usize),
        last, slice::from_raw_parts_mut(output, capacity)) {
        result.calls = reader.calls;
        *clock = result;
        status
    } else {
        (*clock).calls = reader.calls;
        3
    }
}
