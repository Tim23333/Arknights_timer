use crate::battle::{append_attributes, attribute_request, enemy_type, layout};
use crate::context::{json_string, list_array, PREPARATION};
use crate::shop::{at, i32_at, ptr, Sample};
use crate::wire::invalid;
use std::collections::BTreeSet;
use std::fmt::Write as _;
use std::io;

const MAX_PREVIEWS: usize = 96;
const MAX_SKILLS: usize = 32;

pub struct Preview(Option<[u64; 19]>);

impl Preview {
    pub fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        Ok(Self(layout(input, &[0, 1, 4, 5, 8, 9])?))
    }

    pub fn capture(&self, sample: &mut Sample<'_>, guard: u64, phase: i32) -> io::Result<String> {
        let Some(binding) = self.0 else { return Ok("null".into()) };
        if !PREPARATION.contains(&phase) {
            return Ok("null".into());
        }
        sample.framed(guard, |s, frame| read_previews(s, binding, frame))
    }
}

fn members(sample: &mut Sample<'_>, manager: &[u64; 9]) -> io::Result<BTreeSet<(u64, u32)>> {
    let [address, class, preview_off, area_off, area, preview_class, regular, special, list_class] = *manager;
    let raw = sample.one(address, preview_off.max(area_off) as usize + 8)?;
    if ptr(&raw, 0) != class || ptr(&raw, area_off as usize) != area {
        return Err(invalid("garrison preview manager identity"));
    }
    let raw = sample.one(ptr(&raw, preview_off as usize), regular.max(special) as usize + 8)?;
    if ptr(&raw, 0) != preview_class {
        return Err(invalid("garrison preview class changed"));
    }
    let mut result = BTreeSet::new();
    for offset in [regular, special] {
        let list = ptr(&raw, offset as usize);
        if list == 0 {
            continue;
        }
        if ptr(&sample.one(list, 8)?, 0) != list_class {
            return Err(invalid("garrison preview list class changed"));
        }
        let entries = list_array(sample, list, 16, MAX_PREVIEWS)?;
        result.extend(entries.chunks_exact(16).filter_map(|item| {
            let address = ptr(item, 0);
            let uid = u32::from_le_bytes(at(item, 8));
            (address >= 0x10000 && uid != 0).then_some((address, uid))
        }));
    }
    Ok(result)
}

fn read_previews(sample: &mut Sample<'_>, binding: [u64; 19], frame: u32) -> io::Result<String> {
    let layout: [u64; 9] = at_words(&binding[..9]);
    let enemy: [u64; 10] = at_words(&binding[9..]);
    let refs = members(sample, &layout)?;
    let requests = refs.iter().map(|&(address, _)| (address, 0x28)).collect::<Vec<_>>();
    let headers = sample.auxiliary(&requests)?;
    let mut items = Vec::new();
    for ((address, uid), header) in refs.into_iter().zip(headers) {
        let Some(header) = header else { continue };
        if u32::from_le_bytes(at(&header, 0x18)) != uid || header[0x24] != 1 || header[0x25] != 1 {
            continue;
        }
        if let Some(item) = initialized_preview(sample, &enemy, address, uid, ptr(&header, 0))? {
            items.push(item);
        }
    }
    Ok(format!("{{\"sourceFrame\":{frame},\"items\":[{}]}}", items.join(",")))
}

fn at_words<const N: usize>(values: &[u64]) -> [u64; N] {
    values.try_into().expect("fixed preview layout size")
}

fn initialized_preview(sample: &mut Sample<'_>, fields: &[u64; 10], address: u64, uid: u32,
                       class: u64) -> io::Result<Option<String>> {
    let [enemy_class, id, hp, finish, attr, cached, skills, owner, data, key] = fields.map(|field| field as usize);
    if !enemy_type(sample, class, enemy_class as u64)? {
        return Ok(None);
    }
    let size = id.max(hp).max(finish).max(attr).max(skills) + 8;
    let raw = sample.one(address, size)?;
    if ptr(&raw, 0) != class || u32::from_le_bytes(at(&raw, 0x18)) != uid || i32_at(&raw, finish) != 0 {
        return Ok(None);
    }
    let [enemy_id] = match sample.identifiers(&[ptr(&raw, id)]) {
        Ok(value) => value.try_into().expect("single preview identifier"),
        Err(error) if error.kind() == io::ErrorKind::InvalidData => return Ok(None),
        Err(error) => return Err(error),
    };
    let hp = i64::from_le_bytes(at(&raw, hp)) as f64 / 4_294_967_296.0;
    let mut item = format!("{{\"enemyId\":\"{enemy_id}\",\"instanceUid\":{uid},\"hp\":{hp}");
    let attr = ptr(&raw, attr);
    if attr >= 0x10000 {
        if let Some(array) = sample.auxiliary(&[(attr.saturating_add(cached as u64), 8)])?.remove(0) {
            let request = attribute_request(ptr(&array, 0));
            if let Some(block) = sample.auxiliary(&[request])?.remove(0) {
                append_attributes(&mut item, &block);
            }
        }
    }
    match read_skills(sample, ptr(&raw, skills), address, [owner, data, key]) {
        Ok(skills) => write!(item, ",\"skills\":[{}]", skills.join(",")).expect("write to string"),
        Err(error) if error.kind() == io::ErrorKind::InvalidData => (),
        Err(error) => return Err(error),
    }
    item.push('}');
    Ok(Some(item))
}

fn read_skills(sample: &mut Sample<'_>, address: u64, enemy: u64, offsets: [usize; 3])
    -> io::Result<Vec<String>> {
    let [owner, data, key] = offsets;
    let head = sample.one(address, 0x20)?;
    let count = ptr(&head, 0x18) as usize;
    if ptr(&head, 0x10) != 0 || count > MAX_SKILLS {
        return Err(invalid("preview skill array bounds"));
    }
    let list = sample.one(address, 0x20 + count * 8)?;
    if list[..0x20] != head {
        return Err(invalid("preview skill array changed"));
    }
    let requests = list[0x20..].chunks_exact(8).map(|row| (ptr(row, 0), owner.max(data) + 8)).collect::<Vec<_>>();
    let rows = sample.read(&requests)?;
    if rows.iter().any(|row| ptr(row, owner) != enemy) {
        return Err(invalid("preview skill owner changed"));
    }
    let requests = rows.iter().map(|row| {
        let address = ptr(row, data);
        (address, key + 8)
    }).collect::<Vec<_>>();
    let rows = sample.read(&requests)?;
    let addresses = rows.iter().map(|row| ptr(row, key)).collect::<Vec<_>>();
    Ok(sample.strings(&addresses)?.iter().map(|name| json_string(name)).collect())
}
