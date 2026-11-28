use crate::shop::{i32_at, ptr, valid_identifier, Layout, Sample};
use crate::wire::invalid;
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::io;

#[path = "forecast.rs"]
mod forecast;
#[path = "report.rs"]
pub(crate) mod report;

const COUNTS: [usize; 16] = [1, 1, 1, 1, 3, 1, 1, 1, 3, 4, 1, 1, 5, 2, 2, 4];
pub(crate) const PREPARATION: [i32; 5] = [2, 3, 101, 102, 103];

#[derive(Clone, Copy, Eq, PartialEq)]
pub(crate) struct SceneScope {
    pub address: u64,
    pub phase: i32,
    pub round: i32,
    pub observed: i32,
}

pub struct Layouts([Layout; 16], forecast::Forecast);

impl Layouts {
    pub fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        let mut layouts: [Layout; 16] = Default::default();
        for (index, (layout, count)) in layouts.iter_mut().zip(COUNTS).enumerate() {
            *layout = if matches!(index, 1 | 9) {
                Layout::read_counts(input, &[count, count + 1], true)?
            } else {
                Layout::read(input, count, true)?
            };
        }
        Ok(Self(layouts, forecast::Forecast::read(input)?))
    }

    pub fn capture(&self, sample: &mut Sample<'_>, scene: &[u8], layout: &Layout,
                   scope: SceneScope) -> io::Result<(String, Option<i32>)> {
        let SceneScope { phase, round, observed, .. } = scope;
        let game = self.model(sample, ptr(scene, layout.offsets[2]), 0, 1);
        let (self_seat, stage_seed) = match game {
            Ok(raw) => {
                let offsets = &self.0[1].offsets;
                (Some(i32_at(&raw, offsets[0])).filter(|seat| (0..=8).contains(seat)),
                 offsets.get(1).map(|&offset| i32_at(&raw, offset)))
            }
            Err(error) if error.kind() == io::ErrorKind::InvalidData => (None, None),
            Err(error) => return Err(error),
        };
        let players = sample.optional(|s| self.roster(s, scene, layout))?;
        let (preview, lineup) = if PREPARATION.contains(&phase) {
            let source = ptr(scene, layout.offsets[5]);
            let preview = sample.optional(|s| self.preview(s, source, round))?;
            let lineup = match self_seat {
                Some(seat) => sample.optional(|s| self.lineup(s, ptr(scene, layout.offsets[4]), seat))?,
                None => "null".into(),
            };
            (preview, lineup)
        } else {
            ("null".into(), "null".into())
        };
        let forecast = self.1.capture(sample, self, scene, layout, scope)?;
        let seat = self_seat.map_or_else(|| "null".into(), |id| id.to_string());
        let seed = stage_seed.map_or_else(|| "null".into(), |value| value.to_string());
        // obIndex identifies the observed battle seat only after the real game
        // switches view. The WebUI does not infer an observer from this raw code.
        Ok((format!(
            "\"selfSeat\":{seat},\"stageSeed\":{seed},\"observedSeatCode\":{observed},\"players\":{players},\"enemyPreview\":{preview},\"lineup\":{lineup},\"enemyForecast\":{forecast}"
        ), self_seat))
    }

    fn model(&self, sample: &mut Sample<'_>, address: u64, wrap: usize, data: usize) -> io::Result<Vec<u8>> {
        let wrapper = sample.object(address, &self.0[wrap])?;
        sample.object(ptr(&wrapper, self.0[wrap].offsets[0]), &self.0[data])
    }

    fn roster(&self, sample: &mut Sample<'_>, scene: &[u8], layout: &Layout) -> io::Result<String> {
        let [static_wrap, run_wrap] = sample.object_pair(
            (ptr(scene, layout.offsets[3]), &self.0[2]), (ptr(scene, layout.offsets[4]), &self.0[6]))?;
        let [static_model, run_model] = sample.object_pair(
            (ptr(&static_wrap, self.0[2].offsets[0]), &self.0[3]), (ptr(&run_wrap, self.0[6].offsets[0]), &self.0[7]))?;
        let [static_list, run_list] = list_array_pair(sample, [
            ptr(&static_model, self.0[3].offsets[0]), ptr(&run_model, self.0[7].offsets[0]),
        ], 16, 8)?;
        let static_seats = seat_pairs(&static_list)?;
        let runtime = self.runtime_rows(sample, seat_pairs(&run_list)?)?;
        let static_rows = sample.objects(&static_seats.values().copied().collect::<Vec<_>>(), &self.0[4])?;
        let cards = sample.objects(&static_rows.iter().map(|raw| ptr(raw, self.0[4].offsets[1])).collect::<Vec<_>>(), &self.0[5])?;
        let text = cards.iter().map(|raw| ptr(raw, self.0[5].offsets[0]))
            .chain(static_rows.iter().map(|raw| ptr(raw, self.0[4].offsets[2])).filter(|&addr| addr != 0))
            .collect::<Vec<_>>();
        let strings = sample.strings(&text)?;
        let (names, bands) = strings.split_at(cards.len());
        if bands.iter().any(|band| !valid_identifier(band)) {
            return Err(invalid("identifier syntax"));
        }
        let mut bands = bands.iter();
        let status_addresses = static_seats.keys().filter_map(|seat|
            runtime.get(seat).map(|data| ptr(data, self.0[8].offsets[1]))).collect::<Vec<_>>();
        let status = sample.objects(&status_addresses, &self.0[9])?;
        let mut status = status.iter();
        let mut players = Vec::new();
        for ((&seat, raw), name) in static_seats.keys().zip(&static_rows).zip(names) {
            if seat != i32_at(raw, self.0[4].offsets[0]) {
                return Err(invalid("static seat identity"));
            }
            let mut player = format!("{{\"seat\":{seat},\"name\":{}", json_string(name));
            let band_pointer = ptr(raw, self.0[4].offsets[2]);
            if band_pointer != 0 {
                let band = bands.next().expect("one band per non-null pointer");
                write!(player, ",\"bandId\":\"{band}\"").expect("write to string");
            }
            if runtime.contains_key(&seat) {
                let status = status.next().expect("one status per selected seat");
                let offsets = &self.0[9].offsets;
                if i32_at(status, offsets[0]) != seat {
                    return Err(invalid("runtime seat identity"));
                }
                write!(player, ",\"hp\":{},\"gameStateCode\":{},\"connectionCode\":{}",
                       i32_at(status, offsets[1]), i32_at(status, offsets[2]), i32_at(status, offsets[3]))
                    .expect("write to string");
                if let Some(&offset) = offsets.get(4) {
                    match status[offset] {
                        0 => player.push_str(",\"gameFinished\":false"),
                        1 => player.push_str(",\"gameFinished\":true"),
                        _ => (),
                    }
                }
            }
            player.push('}');
            players.push(player);
        }
        Ok(format!("[{}]", players.join(",")))
    }

    fn runtime(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<BTreeMap<i32, Vec<u8>>> {
        let seats = self.runtime_seats(sample, source)?;
        self.runtime_rows(sample, seats)
    }

    fn runtime_rows(&self, sample: &mut Sample<'_>, seats: BTreeMap<i32, u64>)
        -> io::Result<BTreeMap<i32, Vec<u8>>> {
        let rows = sample.objects(&seats.values().copied().collect::<Vec<_>>(), &self.0[8])?;
        // The synchronized runtime DTO can have index=0 even for seat 1.
        // The map key and nested playerStatus.index identify the player.
        Ok(seats.into_keys().zip(rows).collect())
    }

    fn runtime_seats(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<BTreeMap<i32, u64>> {
        let model = self.model(sample, source, 6, 7)?;
        pairs(sample, ptr(&model, self.0[7].offsets[0]))
    }

    fn preview(&self, sample: &mut Sample<'_>, source: u64, round: i32) -> io::Result<String> {
        let model = self.model(sample, source, 10, 11)?;
        let list = list_array(sample, ptr(&model, self.0[11].offsets[0]), 8, 96)?;
        let layout = &self.0[12];
        let objects = sample.objects(&pointer_array(&list), layout)?;
        let entries: Vec<_> = objects.iter().filter(|raw| i32_at(raw, layout.offsets[4]) == round).collect();
        let ids = sample.identifiers(&entries.iter().map(|raw| ptr(raw, layout.offsets[1])).collect::<Vec<_>>())?;
        let rows = entries.iter().zip(ids).map(|(record, id)| {
            let code = i32_at(record, layout.offsets[0]);
            let action = i32_at(record, layout.offsets[2]);
            let count = i32_at(record, layout.offsets[3]);
            format!("{{\"enemyId\":\"{id}\",\"typeCode\":{code},\"actionIndex\":{action},\"count\":{count}}}")
        }).collect::<Vec<_>>();
        Ok(format!("[{}]", rows.join(",")))
    }

    fn lineup(&self, sample: &mut Sample<'_>, source: u64, seat: i32) -> io::Result<String> {
        let seats = self.runtime_seats(sample, source)?;
        let address = *seats.get(&seat).ok_or_else(|| invalid("own seat unavailable"))?;
        let player = sample.object(address, &self.0[8])?;
        let status = sample.object(ptr(&player, self.0[8].offsets[1]), &self.0[9])?;
        if i32_at(&status, self.0[9].offsets[0]) != seat {
            return Err(invalid("lineup seat identity"));
        }
        let board = sample.object(ptr(&player, self.0[8].offsets[2]), &self.0[13])?;
        let [pieces, placed] = list_array_pair(sample, [
            ptr(&board, self.0[13].offsets[0]), ptr(&board, self.0[13].offsets[1]),
        ], 8, 64)?;
        let positions = sample.objects(&pointer_array(&placed), &self.0[15])?;
        let mut by_id = BTreeMap::new();
        let offsets = &self.0[15].offsets;
        for row in positions.iter().filter(|row| i32_at(row, offsets[2]) == 0) {
            let id = i32_at(row, offsets[0]);
            let state = (i32_at(row, offsets[1]), i32_at(row, offsets[3]));
            if by_id.insert(id, state).is_some() {
                return Err(invalid("duplicated chess position"));
            }
        }
        let pieces = sample.objects(&pointer_array(&pieces), &self.0[14])?;
        let offsets = &self.0[14].offsets;
        let ids = sample.identifiers(&pieces.iter().map(|raw| ptr(raw, offsets[1])).collect::<Vec<_>>())?;
        let mut rows = BTreeMap::new();
        for (raw, key) in pieces.iter().zip(ids) {
            let id = i32_at(raw, offsets[0]);
            let pos = by_id.get(&id).map_or_else(|| "null".into(), |&(code, dir)| {
                let (x, y) = decode_position(code);
                format!("{{\"code\":{code},\"x\":{x},\"y\":{y},\"directionCode\":{dir}}}")
            });
            if rows.insert(id, format!("{{\"id\":{id},\"chessId\":\"{key}\",\"position\":{pos}}}")).is_some() {
                return Err(invalid("duplicated chess identity"));
            }
        }
        Ok(format!("[{}]", rows.into_values().collect::<Vec<_>>().join(",")))
    }
}

fn decode_position(code: i32) -> (i32, i32) {
    // GridPosition.Decode: high signed word is row, low unsigned word is column.
    (code & 0xffff, code >> 16)
}

pub(crate) fn list_array(sample: &mut Sample<'_>, address: u64, stride: usize, limit: usize) -> io::Result<Vec<u8>> {
    let list = sample.one(address, 0x20)?;
    let Some((backing, size)) = list_backing(&list, stride, limit)? else { return Ok(Vec::new()) };
    let array = if size <= 4096 { sample.one(backing, size)? } else { sample.contiguous(backing, size)? };
    checked_list_array(array, stride)
}

fn list_array_pair(sample: &mut Sample<'_>, lists: [u64; 2], stride: usize, limit: usize)
    -> io::Result<[Vec<u8>; 2]> {
    let headers = sample.read(&lists.map(|address| (address, 0x20)))?;
    let backing = [list_backing(&headers[0], stride, limit)?, list_backing(&headers[1], stride, limit)?];
    let requests = backing.iter().flatten().copied().collect::<Vec<_>>();
    let mut blocks = sample.read(&requests)?.into_iter();
    let mut arrays = [Vec::new(), Vec::new()];
    for (target, spec) in arrays.iter_mut().zip(backing) {
        if spec.is_some() {
            *target = checked_list_array(blocks.next().expect("one backing block per nonempty list"), stride)?;
        }
    }
    Ok(arrays)
}

fn list_backing(list: &[u8], stride: usize, limit: usize) -> io::Result<Option<(u64, usize)>> {
    let count = usize::try_from(i32_at(list, 0x18)).map_err(|_| invalid("negative list count"))?;
    if count > limit {
        return Err(invalid("list count budget"));
    }
    if count == 0 {
        return Ok(None);
    }
    let array_len = 0x20 + count * stride;
    let address = ptr(list, 0x10);
    if address < 0x10000 {
        return Err(invalid("missing list backing array"));
    }
    Ok(Some((address, array_len)))
}

fn checked_list_array(array: Vec<u8>, stride: usize) -> io::Result<Vec<u8>> {
    let count = (array.len() - 0x20) / stride;
    if ptr(&array, 0x10) != 0 || !(count as u64..=8192).contains(&ptr(&array, 0x18)) {
        return Err(invalid("list array shape"));
    }
    Ok(array[0x20..].to_vec())
}

fn pairs(sample: &mut Sample<'_>, address: u64) -> io::Result<BTreeMap<i32, u64>> {
    let array = list_array(sample, address, 16, 8)?;
    seat_pairs(&array)
}

fn seat_pairs(array: &[u8]) -> io::Result<BTreeMap<i32, u64>> {
    let mut seats = BTreeMap::new();
    for row in array.chunks_exact(16) {
        let seat = i32_at(row, 0);
        if !(0..=8).contains(&seat) || seats.insert(seat, ptr(row, 8)).is_some() {
            return Err(invalid("invalid seat mapping"));
        }
    }
    Ok(seats)
}

fn pointer_array(array: &[u8]) -> Vec<u64> {
    array.chunks_exact(8).map(|row| ptr(row, 0)).collect()
}

pub(crate) fn json_string(value: &str) -> String {
    let mut result = String::from("\"");
    for unit in value.encode_utf16() {
        write!(result, "\\u{unit:04x}").expect("write to string");
    }
    result.push('"');
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_represented_as_ascii_json_without_exposing_the_ipc_format() {
        assert_eq!(json_string("A\"麟😀"), "\"\\u0041\\u0022\\u9e9f\\ud83d\\ude00\"");
    }

    #[test]
    fn position_keeps_column_and_signed_row_distinct() {
        assert_eq!(decode_position(0x0005_0006), (6, 5));
        assert_eq!(decode_position(-0x0001_0000), (0, -1));
    }
}
