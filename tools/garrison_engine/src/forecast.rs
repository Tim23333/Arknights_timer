use super::{list_array, pointer_array, Layouts, SceneScope};
use crate::battle::layout;
use crate::shop::{i32_at, ptr, Layout, Sample};
use crate::wire::invalid;
use std::cell::Cell;
use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::time::{Duration, Instant};

const ROUND_BUDGET: usize = 32;
const PER_ROUND_BUDGET: usize = 96;
const ENTRY_BUDGET: usize = 512;
const RESAMPLE_INTERVAL: Duration = Duration::from_secs(2);
const LOAD_RESAMPLE_INTERVAL: Duration = Duration::from_millis(200);

pub(super) struct Forecast {
    bosses: Layout,
    directory: Option<[u64; 10]>,
    last_read: Cell<Option<(SceneScope, Instant)>>,
}

impl Forecast {
    pub(super) fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        Ok(Self {
            bosses: Layout::read(input, 2, true)?,
            directory: layout(input, &[0, 1, 3, 5, 7, 8, 9])?,
            last_read: Cell::default(),
        })
    }

    pub(super) fn capture(&self, sample: &mut Sample<'_>, context: &Layouts, scene: &[u8],
                          layout: &Layout, scope: SceneScope) -> io::Result<String> {
        let game = ptr(scene, layout.offsets[2]);
        let now = Instant::now();
        // Loading may replace the generated plans before the next round starts.
        let interval = if matches!(scope.phase, 0 | 1) { LOAD_RESAMPLE_INTERVAL } else { RESAMPLE_INTERVAL };
        if self.last_read.get().is_some_and(|(last_scope, start)| {
            last_scope == scope && now.duration_since(start) < interval
        }) {
            return Ok("null".into());
        }
        self.last_read.set(Some((scope, now)));
        sample.optional(|sample| {
            let (mut rounds, mut plans) = match self.directory.filter(|binding| binding[9] == scope.address) {
                Some(binding) => sample.optional_part(|s| read_directory(s, binding, &context.0[12]))?
                    .unwrap_or_default(),
                None => (BTreeSet::new(), BTreeMap::new()),
            };
            if let Some(synchronized) = sample.optional_part(|s| read_sync(s, context, ptr(scene, layout.offsets[5])))? {
                rounds.extend(synchronized.keys());
                plans.extend(synchronized);
            }
            let [boss, hidden] = sample.optional_part(|s| self.read_bosses(s, game, &context.0[0]))?
                .unwrap_or_default();
            if rounds.is_empty() && boss.is_none() && hidden.is_none() {
                return Ok("null".into());
            }
            let rounds = rounds.into_iter().map(|number| number.to_string()).collect::<Vec<_>>().join(",");
            let rows = plans.into_values().flatten().collect::<Vec<_>>().join(",");
            let boss_id = json_id(boss);
            let hidden_id = json_id(hidden);
            Ok(format!("{{\"rounds\":[{rounds}],\"items\":[{rows}],\"bossId\":{boss_id},\"hiddenBossId\":{hidden_id}}}"))
        })
    }

    fn read_bosses(&self, sample: &mut Sample<'_>, game: u64, wrapper: &Layout) -> io::Result<[Option<String>; 2]> {
        let wrap = sample.object(game, wrapper)?;
        let data = sample.object(ptr(&wrap, wrapper.offsets[0]), &self.bosses)?;
        let addresses = [ptr(&data, self.bosses.offsets[0]), ptr(&data, self.bosses.offsets[1])];
        let names = read_ids(sample, addresses.into_iter().collect())?;
        Ok(addresses.map(|address| names.get(&address).cloned()))
    }
}

type RoundPlans = BTreeMap<i32, Vec<String>>;

fn json_id(value: Option<String>) -> String {
    value.map_or_else(|| "null".into(), |id| format!("\"{id}\""))
}

fn valid_round(round: i32) -> bool {
    (1..=99).contains(&round)
}

fn read_sync(sample: &mut Sample<'_>, context: &Layouts, root: u64) -> io::Result<RoundPlans> {
    let model = context.model(sample, root, 10, 11)?;
    let array = list_array(sample, ptr(&model, context.0[11].offsets[0]), 8, ENTRY_BUDGET)?;
    let addresses = pointer_array(&array).into_iter().map(|address| (None, address)).collect::<Vec<_>>();
    read_rows(sample, &context.0[12], &addresses, "scene_sync")
}

fn read_directory(sample: &mut Sample<'_>, binding: [u64; 10], row_layout: &Layout)
    -> io::Result<(BTreeSet<i32>, RoundPlans)> {
    let [manager, manager_class, area_off, area, level_off, level_class, plans_off, plans_class, list_class, _] = binding;
    let owner = sample.one(manager, area_off.max(level_off) as usize + 8)?;
    if ptr(&owner, 0) != manager_class || ptr(&owner, area_off as usize) != area {
        return Err(invalid("forecast manager changed"));
    }
    let levels = sample.one(ptr(&owner, level_off as usize), plans_off as usize + 8)?;
    if ptr(&levels, 0) != level_class {
        return Err(invalid("forecast level manager changed"));
    }
    let list = ptr(&levels, plans_off as usize);
    if ptr(&sample.one(list, 0x20)?, 0) != plans_class {
        return Err(invalid("forecast directory class changed"));
    }
    let pairs = list_array(sample, list, 16, ROUND_BUDGET)?;
    let mut rounds = BTreeSet::new();
    let mut branches = Vec::new();
    for row in pairs.chunks_exact(16) {
        let round = i32_at(row, 0);
        if !valid_round(round) || !rounds.insert(round) {
            return Err(invalid("forecast directory round"));
        }
        branches.push((round, (ptr(row, 8), 0x20)));
    }
    let addresses = directory_rows(sample, &branches, list_class)?;
    let plans = read_rows(sample, row_layout, &addresses, "level_manager")?;
    Ok((rounds, plans))
}

fn directory_rows(sample: &mut Sample<'_>, branches: &[(i32, (u64, usize))], list_class: u64)
    -> io::Result<Vec<(Option<i32>, u64)>> {
    let requests = branches.iter().map(|(_, request)| *request).collect::<Vec<_>>();
    let headers = sample.auxiliary(&requests)?;
    let mut arrays = Vec::new();
    let mut total = 0;
    for ((round, _), header) in branches.iter().zip(headers) {
        let Some(raw) = header else { continue };
        let count = i32_at(&raw, 0x18);
        if ptr(&raw, 0) != list_class || !(1..=PER_ROUND_BUDGET as i32).contains(&count) {
            continue;
        }
        total += count as usize;
        if total > ENTRY_BUDGET {
            return Err(invalid("forecast row budget"));
        }
        arrays.push((*round, (ptr(&raw, 0x10), 0x20 + count as usize * 8)));
    }
    let requests = arrays.iter().map(|(_, request)| *request).collect::<Vec<_>>();
    let data = sample.auxiliary(&requests)?;
    let mut result = Vec::new();
    for ((round, _), data) in arrays.into_iter().zip(data) {
        let Some(raw) = data else { continue };
        let count = (raw.len() - 0x20) / 8;
        if ptr(&raw, 0x10) == 0 && (count as u64..=8192).contains(&ptr(&raw, 0x18)) {
            result.extend(pointer_array(&raw[0x20..]).into_iter().map(|address| (Some(round), address)));
        }
    }
    Ok(result)
}

fn read_rows(sample: &mut Sample<'_>, layout: &Layout, addresses: &[(Option<i32>, u64)], source: &str)
    -> io::Result<RoundPlans> {
    if layout.class == 0 || addresses.is_empty() {
        return Ok(BTreeMap::new());
    }
    let offsets = &layout.offsets;
    let size = offsets.iter().max().expect("validated row layout") + 8;
    let requests = addresses.iter().map(|&(_, address)| (address, size)).collect::<Vec<_>>();
    let entries = sample.auxiliary(&requests)?;
    let mut candidates = Vec::new();
    for ((expected, _), data) in addresses.iter().zip(entries) {
        let Some(raw) = data else { continue };
        if ptr(&raw, 0) != layout.class { continue }
        let round = i32_at(&raw, offsets[4]);
        let count = i32_at(&raw, offsets[3]);
        let id_pointer = ptr(&raw, offsets[1]);
        if usable_row(*expected, round, count, id_pointer) {
            candidates.push((round, count, i32_at(&raw, offsets[0]), i32_at(&raw, offsets[2]), id_pointer));
        }
    }
    let names = read_ids(sample, candidates.iter().map(|row| row.4).collect())?;
    let mut by_round = BTreeMap::new();
    for (round, count, code, action, pointer) in candidates {
        let Some(id) = names.get(&pointer) else { continue };
        by_round.entry(round).or_insert_with(Vec::new).push(format!(
            "{{\"round\":{round},\"enemyId\":\"{id}\",\"typeCode\":{code},\"actionIndex\":{action},\"count\":{count},\"source\":\"{source}\"}}"
        ));
    }
    Ok(by_round)
}

fn read_ids(sample: &mut Sample<'_>, pointers: BTreeSet<u64>) -> io::Result<BTreeMap<u64, String>> {
    let headers = sample.auxiliary(&pointers.iter().map(|&address| (address, 0x14)).collect::<Vec<_>>())?;
    let addresses = pointers.into_iter().zip(headers).filter_map(|(address, raw)| {
        let len = i32_at(&raw?, 0x10);
        if !(1..=96).contains(&len) { return None; }
        Some((address, (address.checked_add(0x14)?, len as usize * 2)))
    }).collect::<Vec<_>>();
    let content = sample.auxiliary(&addresses.iter().map(|(_, request)| *request).collect::<Vec<_>>())?;
    Ok(addresses.into_iter().zip(content).filter_map(|((address, _), raw)| {
        let id = raw?.chunks_exact(2).map(|bytes| {
            let byte = bytes[0];
            (bytes[1] == 0 && (byte.is_ascii_alphanumeric() || b"_.-".contains(&byte)))
                .then_some(char::from(byte))
        }).collect::<Option<String>>()?;
        Some((address, id))
    }).collect())
}

fn usable_row(expected: Option<i32>, round: i32, count: i32, id: u64) -> bool {
    // Some future entries hold zero-count placeholders or a recycled record from another round.
    valid_round(round) && count > 0 && id >= 0x10000 && expected.is_none_or(|key| key == round)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn placeholders_and_recycled_groups_do_not_supply_a_forecast() {
        assert!(!usable_row(Some(8), 1, 3, 0x10000));
        assert!(!usable_row(Some(9), 9, 0, 0));
        assert!(!usable_row(None, 0, 5, 0x10000));
        assert!(usable_row(Some(3), 3, 1, 0x10000));
        assert!(usable_row(None, 14, 2, 0x10000));
    }
}
