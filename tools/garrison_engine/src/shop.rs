use crate::wire::{invalid, Device, MAX_BATCH_REQUESTS};
use crate::context;
use crate::battle;
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::io;
use std::rc::Rc;

const PREPARATION: [i32; 2] = [3, 102];
const MAX_GOODS: usize = 16;
const FIELD_COUNTS: [usize; 8] = [5, 6, 1, 1, 3, 1, 8, 4];

#[derive(Default)]
pub struct Layout {
    pub class: u64,
    pub offsets: Vec<usize>,
}

pub struct Binding {
    root: u64,
    layouts: [Layout; 8],
    context: context::Layouts,
    controller: Controller,
    battle: battle::Layouts,
    preview: crate::preview::Preview,
    chess: crate::chess::Chess,
    report: context::report::Report,
}

impl Binding {
    pub fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        let line = input.next().transpose()?.ok_or_else(|| invalid("empty binding"))?;
        let root = line.parse().map_err(|_| invalid("binding root"))?;
        let controller = Controller::read(input)?;
        let battle = battle::Layouts::read(input)?;
        let preview = crate::preview::Preview::read(input)?;
        let mut layouts: [Layout; 8] = Default::default();
        for (index, (layout, count)) in layouts.iter_mut().zip(FIELD_COUNTS).enumerate() {
            *layout = Layout::read(input, count, matches!(index, 3 | 5..=7))?;
        }
        let context = context::Layouts::read(input)?;
        let chess = crate::chess::Chess::read(input)?;
        let report = context::report::Report::read(input)?;
        Ok(Self { root, layouts, context, controller, battle, preview, chess, report })
    }
}

struct Controller([u64; 9]);

impl Controller {
    fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        let line = input.next().transpose()?.ok_or_else(|| invalid("missing controller binding"))?;
        let fields = line.split_ascii_whitespace().map(str::parse::<u64>).collect::<Result<Vec<_>, _>>()
            .map_err(|_| invalid("controller binding"))?;
        let values: [u64; 9] = fields.try_into().map_err(|_| invalid("controller field count"))?;
        for value in [values[0], values[1], values[4], values[5], values[6]] {
            if !(0x10000..i64::MAX as u64 - 4096).contains(&value) {
                return Err(invalid("controller pointer"));
            }
        }
        for value in [values[2], values[3], values[7], values[8]] {
            if !(1..4096).contains(&value) {
                return Err(invalid("controller offset"));
            }
        }
        Ok(Self(values))
    }

    fn check(&self, sample: &mut Sample<'_>) -> io::Result<()> {
        let [address, class, native, mode, expected_mode, storage, statics, ..] = self.0;
        let parts = sample.read(&[(address, 8), (address + native, 8), (address + mode, 8), (storage, 8)])?;
        if ptr(&parts[0], 0) != class || ptr(&parts[1], 0) == 0
            || ptr(&parts[2], 0) != expected_mode || ptr(&parts[3], 0) != statics {
            return Err(invalid("battle controller replaced"));
        }
        Ok(())
    }

    fn clock(&self, sample: &mut Sample<'_>) -> io::Result<String> {
        let [.., statics, frame, clock] = self.0;
        let (frame, ticks) = sample.device.guarded_clock(statics + frame, statics + clock)?;
        let seconds = ticks as f64 / 4_294_967_296.0;
        Ok(format!("{{\"sourceFrame\":{frame},\"seconds\":{seconds}}}"))
    }
}

pub fn at<const N: usize>(data: &[u8], offset: usize) -> [u8; N] {
    data[offset..offset + N].try_into().expect("validated object bounds")
}

pub fn ptr(data: &[u8], offset: usize) -> u64 { u64::from_le_bytes(at(data, offset)) }
pub fn i32_at(data: &[u8], offset: usize) -> i32 { i32::from_le_bytes(at(data, offset)) }

impl Layout {
    pub fn read(input: &mut impl Iterator<Item = io::Result<String>>, count: usize,
                optional: bool) -> io::Result<Self> {
        Self::read_counts(input, &[count], optional)
    }

    pub fn read_counts(input: &mut impl Iterator<Item = io::Result<String>>, counts: &[usize],
                       optional: bool) -> io::Result<Self> {
        let line = input.next().transpose()?.ok_or_else(|| invalid("missing layout"))?;
        let mut words = line.split_ascii_whitespace();
        if optional && line.is_empty() {
            return Ok(Self::default());
        }
        let class = words.next().and_then(|word| word.parse().ok())
            .filter(|&value| value >= 0x10000).ok_or_else(|| invalid("layout class"))?;
        let offsets = words.map(|word| word.parse::<usize>()
            .ok().filter(|value| (0x10..0x200).contains(value))
            .ok_or_else(|| invalid("layout field")))
            .collect::<io::Result<Vec<_>>>()?;
        if !counts.contains(&offsets.len()) {
            return Err(invalid("layout field count"));
        }
        Ok(Self { class, offsets })
    }

    fn object_size(&self) -> io::Result<usize> {
        if self.class == 0 {
            return Err(invalid("optional layout unavailable"));
        }
        Ok(self.offsets.iter().max().expect("layout validated") + 8)
    }
}

pub struct Sample<'a> {
    device: &'a mut Device,
    witness: BTreeMap<(u64, usize), Rc<[u8]>>,
}

pub(crate) fn contiguous_requests(address: u64, len: usize) -> impl Iterator<Item = (u64, usize)> {
    (0..len).step_by(4096).map(move |offset| {
        (address + offset as u64, (len - offset).min(4096))
    })
}

impl Sample<'_> {
    pub fn auxiliary(&mut self, req: &[(u64, usize)]) -> io::Result<Vec<Option<Vec<u8>>>> {
        let mut output = vec![None; req.len()];
        let requests = req.iter().copied().enumerate()
            .filter(|(_, (address, _))| *address >= 0x10000).collect::<Vec<_>>();
        for chunk in requests.chunks(MAX_BATCH_REQUESTS) {
            let reads = chunk.iter().map(|(_, pair)| *pair).collect::<Vec<_>>();
            let values = self.device.read(&reads)?;
            for ((index, request), block) in chunk.iter().zip(values) {
                if let Some(raw) = &block {
                    if let Some(previous) = self.witness.insert(*request, Rc::from(raw.as_slice())) {
                        if previous.as_ref() != raw.as_slice() {
                            return Err(invalid("object changed during sampling"));
                        }
                    }
                }
                output[*index] = block;
            }
        }
        Ok(output)
    }

    pub fn read(&mut self, req: &[(u64, usize)]) -> io::Result<Vec<Vec<u8>>> {
        self.auxiliary(req)?.into_iter()
            .map(|data| data.ok_or_else(|| invalid("missing memory block"))).collect()
    }

    pub fn contiguous(&mut self, address: u64, len: usize) -> io::Result<Vec<u8>> {
        let requests = contiguous_requests(address, len).collect::<Vec<_>>();
        Ok(self.read(&requests)?.into_iter().flatten().collect())
    }

    pub fn one(&mut self, address: u64, len: usize) -> io::Result<Vec<u8>> {
        Ok(self.read(&[(address, len)])?.remove(0))
    }

    pub fn object(&mut self, address: u64, layout: &Layout) -> io::Result<Vec<u8>> {
        Ok(self.objects(&[address], layout)?.remove(0))
    }

    pub fn objects(&mut self, addresses: &[u64], layout: &Layout) -> io::Result<Vec<Vec<u8>>> {
        if addresses.is_empty() {
            return Ok(Vec::new());
        }
        let size = layout.object_size()?;
        let values = self.read(&addresses.iter().map(|&address| (address, size)).collect::<Vec<_>>())?;
        if values.iter().any(|data| ptr(data, 0) != layout.class) {
            return Err(invalid("class identity changed"));
        }
        Ok(values)
    }

    pub(crate) fn object_pair(&mut self, first: (u64, &Layout), second: (u64, &Layout))
        -> io::Result<[Vec<u8>; 2]> {
        let values = self.read(&[(first.0, first.1.object_size()?), (second.0, second.1.object_size()?)])?;
        if ptr(&values[0], 0) != first.1.class || ptr(&values[1], 0) != second.1.class {
            return Err(invalid("class identity changed"));
        }
        Ok(values.try_into().expect("two packed results"))
    }

    pub fn strings(&mut self, addresses: &[u64]) -> io::Result<Vec<String>> {
        let headers = self.read(&addresses.iter().map(|&address| (address, 0x14)).collect::<Vec<_>>())?;
        let requests = addresses.iter().zip(&headers).map(|(&address, header)| {
            let len = i32_at(header, 0x10);
            if !(1..=96).contains(&len) {
                return Err(invalid("identifier length"));
            }
            Ok((address.checked_add(0x14).ok_or_else(|| invalid("identifier address"))?, len as usize * 2))
        }).collect::<io::Result<Vec<_>>>()?;
        self.read(&requests)?.iter().map(|bytes| {
            let chars = bytes.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]]));
            let value = String::from_utf16(&chars.collect::<Vec<_>>()).map_err(|_| invalid("identifier utf16"))?;
            Ok(value)
        }).collect()
    }

    pub fn identifiers(&mut self, addresses: &[u64]) -> io::Result<Vec<String>> {
        let values = self.strings(addresses)?;
        if values.iter().any(|value| !valid_identifier(value)) {
            return Err(invalid("identifier syntax"));
        }
        Ok(values)
    }

    pub fn optional(&mut self, read: impl FnOnce(&mut Self) -> io::Result<String>) -> io::Result<String> {
        let base = self.witness.clone();
        let result = read(self).and_then(|value| self.verify(None).map(|()| value));
        self.witness = base;
        match result {
            Err(error) if error.kind() == io::ErrorKind::InvalidData => Ok("null".into()),
            value => value,
        }
    }

    pub(crate) fn optional_part<T>(&mut self, read: impl FnOnce(&mut Self) -> io::Result<T>)
        -> io::Result<Option<T>> {
        let base = self.witness.clone();
        match read(self) {
            Ok(value) => Ok(Some(value)),
            Err(error) if error.kind() == io::ErrorKind::InvalidData => {
                self.witness = base;
                Ok(None)
            }
            Err(error) => Err(error),
        }
    }

    fn frame(&mut self, guard: u64) -> io::Result<u32> {
        let data = self.device.read(&[(guard, 4)])?.remove(0);
        Ok(u32::from_le_bytes(at(&data.ok_or_else(|| invalid("missing game frame"))?, 0)))
    }

    pub fn framed(&mut self, guard: u64, read: impl FnOnce(&mut Self, u32) -> io::Result<String>) -> io::Result<String> {
        let base = self.witness.clone();
        let result = (|| -> io::Result<String> {
            let start = self.frame(guard)?;
            let value = read(self, start)?;
            self.verify(Some((guard, start)))?;
            Ok(value)
        })();
        self.witness = base;
        match result {
            Err(error) if error.kind() == io::ErrorKind::InvalidData => Ok("null".into()),
            value => value,
        }
    }

    fn verify(&mut self, frame: Option<(u64, u32)>) -> io::Result<()> {
        let mut requests = self.witness.keys().copied().collect::<Vec<_>>();
        if let Some((address, _)) = frame {
            // memsrv executes a packed read in order. The frame is read after every witness.
            requests.push((address, 4));
        }
        let mut again = Vec::with_capacity(requests.len());
        for chunk in requests.chunks(MAX_BATCH_REQUESTS) {
            again.extend(self.device.read(chunk)?);
        }
        if self.witness.values().zip(&again).any(|(before, after)| Some(before.as_ref()) != after.as_deref()) {
            return Err(invalid("snapshot changed during sampling"));
        }
        if let Some((_, start)) = frame {
            let last = again.last().and_then(Option::as_ref).ok_or_else(|| invalid("missing game frame"))?;
            if u32::from_le_bytes(at(last, 0)) != start {
                return Err(invalid("garrison enemies span logic frames"));
            }
        }
        Ok(())
    }
}

pub(crate) fn valid_identifier(value: &str) -> bool {
    value.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"_.-".contains(&byte))
}

pub fn sample(device: &mut Device, binding: &Binding) -> io::Result<String> {
    let mut s = Sample { device, witness: BTreeMap::new() };
    binding.controller.check(&mut s)?;
    let [info, scene, state_wrap, prep_wrap, state, prep, shop, goods] = &binding.layouts;
    let root = s.object(binding.root, info)?;
    if root[info.offsets[0]] != 1 {
        return Err(invalid("inactive scene"));
    }
    let scene_address = ptr(&root, info.offsets[4]);
    let model = s.object(scene_address, scene)?;
    let summary = s.object(ptr(&model, scene.offsets[0]), state_wrap)?;
    let status = s.object(ptr(&summary, state_wrap.offsets[0]), state)?;
    let phase = i32_at(&status, state.offsets[0]);
    let round = i32_at(&status, state.offsets[1]);
    let observed_seat = i32_at(&status, state.offsets[2]);
    let names = s.identifiers(&info.offsets[1..4].iter().map(|&off| ptr(&root, off)).collect::<Vec<_>>())?;
    let scope = context::SceneScope { address: scene_address, phase, round, observed: observed_seat };
    let (context, seat) = binding.context.capture(&mut s, &model, scene, scope)?;
    let shop_json = if PREPARATION.contains(&phase) {
        s.optional(|s| {
            let wrap = s.object(ptr(&model, scene.offsets[1]), prep_wrap)?;
            let player = s.object(ptr(&wrap, prep_wrap.offsets[0]), prep)?;
            let store = s.object(ptr(&player, prep.offsets[0]), shop)?;
            product_snapshot(s, &store, shop, goods, |s, ids| {
                binding.chess.shop_characters(s, binding.battle.area, seat, ids)
            })
        })?
    } else {
        "null".into()
    };
    let controller = binding.controller.0;
    let preview_units = binding.preview.capture(&mut s, controller[6] + controller[7], phase)?;
    let map = binding.battle.map(&mut s, controller[0], phase)?;
    let enemies = binding.battle.enemies(&mut s, controller[0], controller[6] + controller[7], phase)?;
    let chess = binding.chess.capture(&mut s, controller[0], controller[6] + controller[7],
                                      binding.battle.area, phase, seat, observed_seat)?;
    let report = binding.report.capture(&mut s, &binding.context, &model, scene, scope, &names, seat)?;
    let clock = s.optional(|s| binding.controller.clock(s))?;
    s.verify(None)?;
    // Identity pointers are consumed privately by the owner and never published.
    Ok(format!("{{\"identity\":{scene_address},\"stageId\":\"{}\",\"sceneId\":\"{}\",\"modeId\":\"{}\",\"phase\":{phase},\"round\":{round},\"shop\":{shop_json},\"battleClock\":{clock},\"map\":{map},\"battleEnemies\":{enemies},\"previewUnits\":{preview_units},\"chessState\":{chess},\"reportEvidence\":{report},{context}}}",
               names[0], names[1], names[2]))
}

fn product_snapshot(s: &mut Sample<'_>, store: &[u8], shop: &Layout, goods: &Layout,
                    characters: impl FnOnce(&mut Sample<'_>, &[String]) -> io::Result<String>) -> io::Result<String> {
    let listing = s.one(ptr(store, shop.offsets[0]), 0x20)?;
    let count = i32_at(&listing, 0x18);
    if !(0..=MAX_GOODS as i32).contains(&count) {
        return Err(invalid("product count"));
    }
    let count = count as usize;
    let array = s.one(ptr(&listing, 0x10), 0x20 + count * 8)?;
    if ptr(&array, 0x10) != 0 || !(count as u64..=64).contains(&ptr(&array, 0x18)) {
        return Err(invalid("product array"));
    }
    let products = s.objects(&(0..count).map(|i| ptr(&array, 0x20 + i * 8)).collect::<Vec<_>>(), goods)?;
    let ids = s.identifiers(&products.iter().map(|raw| ptr(raw, goods.offsets[0])).collect::<Vec<_>>())?;
    let mut items = BTreeMap::new();
    for (id, raw) in ids.iter().zip(&products) {
        let slot = i32_at(raw, goods.offsets[1]);
        let price = i32_at(raw, goods.offsets[2]);
        let frozen = raw[goods.offsets[3]];
        if !(0..32).contains(&slot) || !(0..=999).contains(&price) || frozen > 1 {
            return Err(invalid("product value"));
        }
        if items.insert(slot, format!("{{\"slotId\":{slot},\"chessId\":\"{id}\",\"price\":{price},\"isFrozen\":{}}}", frozen == 1)).is_some() {
            return Err(invalid("duplicate product slot"));
        }
    }
    let fields = ["refreshSeq", "level", "coin", "refreshPrice", "freeRefreshRemaining", "goodsType"];
    let mut json = String::from("{");
    for (&off, name) in shop.offsets[1..].iter().zip(fields) {
        write!(json, "\"{name}\":{},", i32_at(store, off)).expect("write to string");
    }
    let frozen = products.first().map(|raw| raw[goods.offsets[3]] != 0)
        .filter(|&value| products.iter().all(|raw| (raw[goods.offsets[3]] != 0) == value));
    let frozen = frozen.map_or("null", |value| if value { "true" } else { "false" });
    let special = store[shop.offsets[7]] == 1;
    write!(json, "\"specialRefresh\":{special},\"frozen\":{frozen},\"items\":[{}]",
           items.into_values().collect::<Vec<_>>().join(","))
        .expect("write to string");
    if i32_at(store, shop.offsets[6]) == 0 && !ids.is_empty() {
        // A missing identity must leave the slot, price and freeze data available.
        let identities = s.optional(|s| characters(s, &ids))?;
        if identities != "null" {
            write!(json, ",\"characterIdentities\":{identities}").expect("write to string");
        }
    }
    json.push('}');
    Ok(json)
}
