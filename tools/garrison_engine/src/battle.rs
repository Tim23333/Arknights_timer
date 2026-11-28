use crate::shop::{at, i32_at, ptr, Sample};
use crate::wire::invalid;
use std::collections::{BTreeMap, BTreeSet};
use std::io;

pub(crate) const ACTIVE_BATTLE: [i32; 4] = [4, 5, 6, 104];
const MAX_TILES: usize = 4096;
const MAX_ENEMIES: usize = 384;
// Android ObscuredFP is backed by ObscuredLong, including the guard fields.
const ATTRIBUTE_STRIDE: usize = 0x28;
pub(crate) const CORE_ATTRIBUTES: [&str; 4] = ["maxHp", "attack", "defense", "resistance"];

pub struct Layouts {
    map: Option<[u64; 13]>,
    enemies: Option<[u64; 13]>,
    pub(crate) area: Option<[u64; 8]>,
}

impl Layouts {
    pub fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        Ok(Self {
            map: layout(input, &[1, 3, 6])?,
            enemies: layout(input, &[1, 3, 6])?,
            area: layout(input, &[0, 1, 4])?,
        })
    }

    pub fn map(&self, sample: &mut Sample<'_>, controller: u64, phase: i32) -> io::Result<String> {
        let Some(offsets) = self.map else { return Ok("null".into()) };
        sample.optional(|s| read_map(s, controller, offsets, self.area, matches!(phase, 2 | 3 | 101..=103)))
    }

    pub fn enemies(&self, sample: &mut Sample<'_>, controller: u64, guard: u64,
                   phase: i32) -> io::Result<String> {
        let Some(offsets) = self.enemies else { return Ok("null".into()) };
        if !ACTIVE_BATTLE.contains(&phase) {
            return Ok("null".into());
        }
        sample.framed(guard, |s, frame| read_enemies(s, controller, offsets, frame))
    }
}

pub(crate) fn layout<const N: usize>(input: &mut impl Iterator<Item = io::Result<String>>, pointers: &[usize])
    -> io::Result<Option<[u64; N]>> {
    let line = input.next().transpose()?.ok_or_else(|| invalid("missing battle layout"))?;
    if line.is_empty() {
        return Ok(None);
    }
    let words = line.split_ascii_whitespace().map(str::parse::<u64>)
        .collect::<Result<Vec<_>, _>>().map_err(|_| invalid("invalid battle layout"))?;
    let values: [u64; N] = words.try_into().map_err(|_| invalid("battle layout field count"))?;
    for (index, &word) in values.iter().enumerate() {
        let valid = if pointers.contains(&index) { word >= 0x10000 }
                    else { (0x10..=0x1000).contains(&word) };
        if !valid {
            return Err(invalid("invalid battle layout field"));
        }
    }
    Ok(Some(values))
}

fn pointer(sample: &mut Sample<'_>, object: u64, offset: u64) -> io::Result<u64> {
    let address = object.checked_add(offset).ok_or_else(|| invalid("invalid object pointer"))?;
    let location = ptr(&sample.one(address, 8)?, 0);
    if location < 0x10000 {
        return Err(invalid("object not initialized"));
    }
    Ok(location)
}

pub(crate) fn typed(sample: &mut Sample<'_>, object: u64, class: u64) -> io::Result<()> {
    if ptr(&sample.one(object, 8)?, 0) != class {
        return Err(invalid("battle object class changed"));
    }
    Ok(())
}

fn typed_pointers<const N: usize>(sample: &mut Sample<'_>, object: u64, class: u64,
                                  offsets: [u64; N]) -> io::Result<[u64; N]> {
    let mut requests = Vec::with_capacity(1 + N);
    requests.push((object, 8));
    for offset in offsets {
        let address = object.checked_add(offset).ok_or_else(|| invalid("invalid object pointer"))?;
        requests.push((address, 8));
    }
    let blocks = sample.read(&requests)?;
    if ptr(&blocks[0], 0) != class {
        return Err(invalid("battle object class changed"));
    }
    let mut pointers = [0; N];
    for (target, block) in pointers.iter_mut().zip(&blocks[1..]) {
        *target = ptr(block, 0);
        if *target < 0x10000 {
            return Err(invalid("object not initialized"));
        }
    }
    Ok(pointers)
}

fn read_map(sample: &mut Sample<'_>, controller: u64, offsets: [u64; 13],
            area: Option<[u64; 8]>, hand: bool) -> io::Result<String> {
    let [map_off, map_class, data_off, data_class, grid_off, tile_array_off,
         tile_class, key, height, build, passable, side, advanced] = offsets;
    let map = pointer(sample, controller, map_off)?;
    let [data] = typed_pointers(sample, map, map_class, [data_off])?;
    let [grid, definitions] = typed_pointers(sample, data, data_class, [grid_off, tile_array_off])?;
    let headers = sample.read(&[(grid, 0x20), (definitions, 0x20)])?;
    let header = &headers[0];
    let shape = sample.one(ptr(header, 0x10), 0x20)?;
    let rows = bounded_count(ptr(&shape, 0), 128)?;
    let cols = bounded_count(ptr(&shape, 0x10), 128)?;
    let size = rows * cols;
    if size == 0 || size > MAX_TILES || ptr(header, 0x18) != size as u64 {
        return Err(invalid("map bounds"));
    }
    let area = match area {
        Some(binding) => sample.optional_part(|s| area_bounds(s, binding, rows, cols, hand))?,
        None => None,
    };
    let (x_min, y_min, x_max, y_max) = area.unwrap_or((0, 0, cols - 1, rows - 1));
    let cells = sample.contiguous(grid + 0x20, size * 2)?;
    let indices: Vec<_> = cells.chunks_exact(2).map(|pair| u16::from_le_bytes([pair[0], pair[1]]) as usize).collect();
    let cells = indices.iter().enumerate().filter_map(|(index, &definition)| {
        let row = rows - index / cols - 1;
        let col = index % cols;
        ((x_min..=x_max).contains(&col) && (y_min..=y_max).contains(&row))
            .then(|| (row - y_min, col - x_min, definition))
    }).collect::<Vec<_>>();
    let used: BTreeSet<_> = cells.iter().map(|&(_, _, definition)| definition).collect();
    let header = &headers[1];
    let count = bounded_count(ptr(header, 0x18), MAX_TILES)?;
    if ptr(header, 0x10) != 0 || used.last().is_none_or(|&index| index >= count) {
        return Err(invalid("map definition indices"));
    }
    let addresses = sample.read(&used.iter().map(|&i| (definitions + 0x20 + 8 * i as u64, 8)).collect::<Vec<_>>())?;
    let size = [key, height, build, passable, side, advanced].into_iter().max().unwrap() as usize + 8;
    let blocks = sample.read(&addresses.iter().map(|raw| (ptr(raw, 0), size)).collect::<Vec<_>>())?;
    if blocks.iter().any(|raw| ptr(raw, 0) != tile_class) {
        return Err(invalid("tile definition class changed"));
    }
    let names = sample.identifiers(&blocks.iter().map(|raw| ptr(raw, key as usize)).collect::<Vec<_>>())?;
    let tiles = used.into_iter().zip(names).zip(blocks).map(|((idx, name), block)| {
        let val = |offset| i32_at(&block, offset as usize);
        (idx, format!("\"tileKey\":\"{name}\",\"heightType\":{},\"buildableType\":{},\"passableMask\":{},\"playerSideMask\":{},\"advancedBuildableMask\":{}",
                      val(height), val(build), val(passable), val(side), val(advanced)))
    }).collect::<BTreeMap<_, _>>();
    let output = cells.iter().map(|(row, col, definition)| {
        format!("{{\"row\":{row},\"col\":{col},{}}}", tiles[definition])
    }).collect::<Vec<_>>();
    let scope = if area.is_some() { "current" } else { "whole" };
    let rows = y_max - y_min + 1;
    let cols = x_max - x_min + 1;
    Ok(format!("{{\"rows\":{rows},\"cols\":{cols},\"originX\":{x_min},\"originY\":{y_min},\"scope\":\"{scope}\",\"layer\":\"base\",\"tiles\":[{}]}}",
               output.join(",")))
}

fn area_bounds(sample: &mut Sample<'_>, layout: [u64; 8], rows: usize, cols: usize, hand: bool)
    -> io::Result<(usize, usize, usize, usize)> {
    let [area, area_class, battle, reserve, set_class, slots, count, last] = layout;
    typed(sample, area, area_class)?;
    let mut points = grids(sample, area, battle, set_class, [slots, count, last])?;
    if points.is_empty() {
        return Err(invalid("active garrison area is empty"));
    }
    if hand {
        points.extend(grids(sample, area, reserve, set_class, [slots, count, last])?);
    }
    let mut bounds = (cols, rows, 0, 0);
    for (x, y) in points {
        if !(0..cols as i32).contains(&x) || !(0..rows as i32).contains(&y) {
            return Err(invalid("area geometry outside map"));
        }
        bounds.0 = bounds.0.min(x as usize);
        bounds.1 = bounds.1.min(y as usize);
        bounds.2 = bounds.2.max(x as usize);
        bounds.3 = bounds.3.max(y as usize);
    }
    Ok(bounds)
}

pub(crate) struct GridSet {
    pub(crate) slots: u64,
    count: usize,
    last: usize,
}

impl GridSet {
    pub(crate) fn decode(data: &[u8], class: u64, fields: [u64; 3]) -> io::Result<Option<Self>> {
        let [slot_off, count_off, last_off] = fields;
        if ptr(data, 0) != class {
            return Err(invalid("area grid set type changed"));
        }
        let count = bounded_count(i32_at(data, count_off as usize) as u64, MAX_TILES)?;
        if count == 0 {
            return Ok(None);
        }
        let last = bounded_count(i32_at(data, last_off as usize) as u64, MAX_TILES)?;
        Ok(Some(Self { slots: ptr(data, slot_off as usize), count, last }))
    }

    pub(crate) fn check_header(&self, header: &[u8]) -> io::Result<()> {
        if self.count > self.last || ptr(header, 0x10) != 0 || ptr(header, 0x18) < self.last as u64 {
            return Err(invalid("area grid set bounds"));
        }
        Ok(())
    }

    pub(crate) fn storage(&self) -> (u64, usize) {
        (self.slots + 0x20, self.last * 16)
    }

    pub(crate) fn points(&self, contents: &[u8]) -> io::Result<Vec<(i32, i32)>> {
        let points = contents.chunks_exact(16).filter(|slot| i32_at(slot, 0) >= 0)
            .map(|slot| (i32_at(slot, 12), i32_at(slot, 8))).collect::<Vec<_>>();
        if points.len() != self.count {
            return Err(invalid("area grid set count"));
        }
        Ok(points)
    }
}

pub(crate) fn grid_set_size(fields: [u64; 3]) -> usize {
    fields.into_iter().max().expect("three grid offsets") as usize + 8
}

pub(crate) fn grids(sample: &mut Sample<'_>, area: u64, offset: u64, class: u64, fields: [u64; 3])
    -> io::Result<Vec<(i32, i32)>> {
    let set = ptr(&sample.one(area + offset, 8)?, 0);
    if set == 0 {
        return Ok(Vec::new());
    }
    let data = sample.one(set, grid_set_size(fields))?;
    let Some(grid) = GridSet::decode(&data, class, fields)? else {
        return Ok(Vec::new());
    };
    grid.check_header(&sample.one(grid.slots, 0x20)?)?;
    let (address, len) = grid.storage();
    grid.points(&sample.contiguous(address, len)?)
}

fn bounded_count(value: u64, limit: usize) -> io::Result<usize> {
    if value > limit as u64 {
        return Err(invalid("battle collection size"));
    }
    Ok(value as usize)
}

pub(crate) fn enemy_type(sample: &mut Sample<'_>, mut class: u64, target: u64) -> io::Result<bool> {
    for _ in 0..8 {
        if class == target {
            return Ok(true);
        }
        if class < 0x10000 {
            return Ok(false);
        }
        let raw = sample.one(class, 0x80)?;
        if ptr(&raw, 0x78) != class {
            return Ok(false);
        }
        class = ptr(&raw, 0x58);
    }
    Ok(false)
}

pub(crate) fn attribute_request(address: u64) -> (u64, usize) {
    (address, 0x20 + CORE_ATTRIBUTES.len() * ATTRIBUTE_STRIDE)
}

pub(crate) fn append_attributes(json: &mut String, block: &[u8]) {
    if ptr(block, 0x10) != 0 || ptr(block, 0x18) < CORE_ATTRIBUTES.len() as u64 {
        return;
    }
    for (i, label) in CORE_ATTRIBUTES.into_iter().enumerate() {
        let slot = 0x20 + i * ATTRIBUTE_STRIDE;
        if block[slot + 0x10] == 1 {
            let bits = ptr(block, slot) ^ ptr(block, slot + 8);
            let value = (bits as i64) as f64 / 4_294_967_296.0;
            json.push_str(&format!(",\"{label}\":{value}"));
        }
    }
}

fn read_enemies(sample: &mut Sample<'_>, controller: u64, offsets: [u64; 13], frame: u32)
    -> io::Result<String> {
    let [manager_off, manager_class, list_off, list_class, array_off, count_off,
         enemy_class, id_off, hp_off, finish_off, attr_off, pos_off, cached_off] = offsets;
    let manager = pointer(sample, controller, manager_off)?;
    let [list] = typed_pointers(sample, manager, manager_class, [list_off])?;
    let list_header = sample.one(list, count_off.max(array_off) as usize + 8)?;
    if ptr(&list_header, 0) != list_class {
        return Err(invalid("enemy collection class changed"));
    }
    let count = bounded_count(i32_at(&list_header, count_off as usize) as u64, MAX_ENEMIES)?;
    if count == 0 {
        return Ok(format!("{{\"sourceFrame\":{frame},\"items\":[]}}"));
    }
    let array = sample.one(ptr(&list_header, array_off as usize), 0x20 + count * 8)?;
    if ptr(&array, 0x10) != 0 || !(count as u64..=8192).contains(&ptr(&array, 0x18)) {
        return Err(invalid("enemy collection array"));
    }
    let size = id_off.max(hp_off).max(finish_off).max(attr_off).max(pos_off) as usize + 8;
    let addresses = array[0x20..].chunks_exact(8).map(|row| (ptr(row, 0), size)).collect::<Vec<_>>();
    let blocks = sample.read(&addresses)?;
    let mut valid_classes = BTreeMap::new();
    let mut members = Vec::new();
    let mut ids = BTreeSet::new();
    for raw in &blocks {
        let class = ptr(raw, 0);
        let allowed = if let Some(&result) = valid_classes.get(&class) { result } else {
            let result = enemy_type(sample, class, enemy_class)?;
            valid_classes.insert(class, result);
            result
        };
        // Unit identity, inited and borned were checked against the Android roster.
        if allowed && raw[0x24] == 1 && raw[0x25] == 1 && i32_at(raw, finish_off as usize) == 0 {
            let uid = u32::from_le_bytes(at(raw, 0x18));
            if uid == 0 || !ids.insert(uid) {
                return Err(invalid("enemy instance identity"));
            }
            members.push((uid, raw));
        }
    }
    let keys = sample.identifiers(&members.iter().map(|(_, raw)| ptr(raw, id_off as usize)).collect::<Vec<_>>())?;
    let attributes = sample.auxiliary(&members.iter().map(|(_, raw)|
        (ptr(raw, attr_off as usize).saturating_add(cached_off), 8)).collect::<Vec<_>>())?;
    let requests = attributes.iter().filter_map(|raw| raw.as_ref())
        .map(|raw| attribute_request(ptr(raw, 0))).collect::<Vec<_>>();
    let attr_blocks = sample.auxiliary(&requests)?;
    let mut values = attr_blocks.iter();
    let items = members.iter().zip(keys).zip(attributes).map(|(((uid, raw), key), attribute)| {
        let hp = i64::from_le_bytes(at(raw, hp_off as usize)) as f64 / 4_294_967_296.0;
        let x = f32::from_le_bytes(at(raw, pos_off as usize));
        let y = f32::from_le_bytes(at(raw, pos_off as usize + 4));
        let pos = if x.is_finite() && y.is_finite() && x.abs() < 1000.0 && y.abs() < 1000.0 {
            format!("{{\"x\":{x},\"y\":{y}}}")
        } else { "null".into() };
        let mut item = format!("{{\"id\":\"{uid}\",\"enemyId\":\"{key}\",\"hp\":{hp},\"position\":{pos}");
        if let Some(Some(block)) = attribute.and_then(|_| values.next()) {
            append_attributes(&mut item, block);
        }
        item.push('}');
        item
    }).collect::<Vec<_>>();
    Ok(format!("{{\"sourceFrame\":{frame},\"items\":[{}]}}", items.join(",")))
}
