use crate::battle::{enemy_type, grid_set_size, grids, layout, typed, GridSet, ACTIVE_BATTLE};
use crate::context::{list_array, PREPARATION};
use crate::context::report::{dictionary_rows, DeferredLayout};
use crate::shop::{at, contiguous_requests, i32_at, ptr, Layout, Sample};
use crate::wire::invalid;
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::io;

const MAX_PIECES: usize = 384;
const MAX_SHOP_IDENTITIES: usize = 1024;

pub struct Chess {
    roots: Option<[u64; 4]>,
    deployment: Option<[u64; 9]>,
    layouts: [Layout; 6],
    shop_model: DeferredLayout,
    shop_seats: DeferredLayout,
    shop_list: DeferredLayout,
    shop_index: RefCell<Option<ShopIndex>>,
}

struct ShopIndex {
    list: u64,
    entries: Vec<u8>,
    by_id: BTreeMap<String, u64>,
}

impl Chess {
    pub fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        let roots = layout(input, &[0, 1, 2])?;
        let deployment = layout(input, &[0, 1, 2])?;
        let mut layouts: [Layout; 6] = Default::default();
        for (index, (entry, count)) in layouts.iter_mut().zip([2, 1, 1, 1, 8, 2]).enumerate() {
            *entry = if index == 1 {
                Layout::read_counts(input, &[count, count + 1], roots.is_none())?
            } else {
                Layout::read(input, count, roots.is_none())?
            };
        }
        Ok(Self {
            roots, deployment, layouts,
            shop_model: DeferredLayout::late("AutoChessSquadModel", "Torappu.Battle.AutoChess", &["m_chessSquadDB"]),
            shop_seats: DeferredLayout::late("Dictionary`2", "System.Collections.Generic", &["_entries", "_count", "_freeCount"]),
            shop_list: DeferredLayout::late("ListDict`2", "Torappu", &[]),
            shop_index: RefCell::default(),
        })
    }

    pub fn shop_characters(&self, sample: &mut Sample<'_>, area: Option<[u64; 8]>, seat: Option<i32>,
                           goods: &[String]) -> io::Result<String> {
        let targets = goods.iter().filter(|id| id.starts_with("chess_char_")).collect::<BTreeSet<_>>();
        let (Some([manager, _, advanced, key_off]), Some(area), Some(seat)) = (self.roots, area, seat) else {
            return Ok("null".into());
        };
        let [manager_layout, center_layout, .., squad] = &self.layouts;
        let Some(&model_off) = center_layout.offsets.get(1) else { return Ok("null".into()); };
        if targets.is_empty() {
            return Ok("null".into());
        }
        let manager = sample.object(manager, manager_layout)?;
        if ptr(&manager, manager_layout.offsets[1]) != area[0] {
            return Err(invalid("garrison shop area replaced"));
        }
        let center = sample.object(ptr(&manager, manager_layout.offsets[0]), center_layout)?;
        let model = ptr(&center, model_off);
        let layout = self.shop_model.resolve(sample, model)?;
        let model = sample.object(model, &layout)?;
        let dictionary = ptr(&model, layout.offsets[0]);
        let layout = self.shop_seats.resolve(sample, dictionary)?;
        let (entries, active) = dictionary_rows(sample, dictionary, &layout, 24)?;
        let mut lists = BTreeMap::new();
        for row in entries.chunks_exact(24).filter(|row| i32_at(row, 0) >= 0) {
            let owner = i32_at(row, 8);
            if !(0..=8).contains(&owner) || lists.insert(owner, ptr(row, 16)).is_some() {
                return Err(invalid("garrison shop seat identity"));
            }
        }
        let Some(&list) = lists.get(&seat).filter(|_| lists.len() == active) else {
            return Err(invalid("garrison shop seat unavailable"));
        };
        let layout = self.shop_list.resolve(sample, list)?;
        typed(sample, list, layout.class)?;
        let entries = list_array(sample, list, 16, MAX_SHOP_IDENTITIES)?;
        let mut index = self.shop_index.borrow_mut();
        if !index.as_ref().is_some_and(|cache| cache.list == list && cache.entries == entries) {
            let ids = sample.identifiers(&entries.chunks_exact(16).map(|row| ptr(row, 0)).collect::<Vec<_>>())?;
            let by_id: BTreeMap<_, _> = ids.into_iter().zip(entries.chunks_exact(16).map(|row| ptr(row, 8))).collect();
            if by_id.len() != entries.len() / 16 {
                return Err(invalid("duplicate garrison shop chess ID"));
            }
            *index = Some(ShopIndex { list, entries, by_id });
        }
        let matches = targets.into_iter().filter_map(|id| index.as_ref()?.by_id.get(id).map(|&addr| (id, addr)))
            .collect::<Vec<_>>();
        let identities = squad_identities(sample, &matches.iter().map(|&(_, addr)| addr).collect::<Vec<_>>(),
                                          squad, advanced, key_off as usize)?;
        let fields = matches.into_iter().zip(identities)
            .filter_map(|((id, _), identity)| identity.and_then(|(kind, character)| {
                character.map(|character| format!("\"{id}\":{{\"characterId\":\"{character}\",\"squadType\":{kind}}}"))
            })).collect::<Vec<_>>();
        Ok(format!("{{{}}}", fields.join(",")))
    }

    pub fn capture(&self, sample: &mut Sample<'_>, controller: u64, guard: u64,
                   area: Option<[u64; 8]>, phase: i32, seat: Option<i32>, observed: i32) -> io::Result<String> {
        let (Some(roots), Some(area), Some(seat)) = (self.roots, area, seat) else {
            return Ok("null".into());
        };
        if PREPARATION.contains(&phase) {
            let home_view = observed == seat;
            return sample.optional(|s| self.read_rows(s, controller, roots, area, seat, None, home_view));
        }
        if ACTIVE_BATTLE.contains(&phase) && self.deployment.is_some() {
            return sample.framed(guard, |s, frame| self.read_rows(s, controller, roots, area, seat, Some(frame), false));
        }
        Ok("null".into())
    }

    fn read_rows(&self, sample: &mut Sample<'_>, controller: u64, roots: [u64; 4],
                 area: [u64; 8], seat: i32, frame: Option<u32>, home_view: bool) -> io::Result<String> {
        let [manager, list_class, advanced, key_off] = roots;
        let [manager_layout, center, battle, map, piece, squad] = &self.layouts;
        let [area_address, area_class, ..] = area;
        let manager = sample.object(manager, manager_layout)?;
        if ptr(&manager, manager_layout.offsets[1]) != area_address {
            return Err(invalid("garrison chess area replaced"));
        }
        typed(sample, area_address, area_class)?;
        let center = sample.object(ptr(&manager, manager_layout.offsets[0]), center)?;
        let battle = sample.object(ptr(&center, self.layouts[1].offsets[0]), battle)?;
        let map = sample.object(ptr(&battle, self.layouts[2].offsets[0]), map)?;
        let source = ptr(&map, self.layouts[3].offsets[0]);
        typed(sample, source, list_class)?;
        let entries = list_array(sample, source, 16, MAX_PIECES)?;
        let pieces = pieces_for_seat(sample, &entries, piece, seat)?;
        if let Some(frame) = frame {
            let layout = self.deployment.ok_or_else(|| invalid("missing deployment layout"))?;
            let (grid, registered) = deployment_inputs(sample, controller, area, layout)?;
            let pieces = pieces.into_iter().filter(|piece| grid.contains(&(piece.x, piece.y))).collect();
            let live = live_pieces(sample, pieces, &registered, layout)?;
            let entries = describe_pieces(sample, &live, squad, advanced, key_off as usize, false)?;
            Ok(format!("{{\"sourceFrame\":{frame},\"deployed\":[{}]}}", entries.join(",")))
        } else {
            let identities = (squad, advanced, key_off as usize);
            let cards = preparation_rows(sample, &pieces, area, area[3], identities, false)?;
            let formation = if home_view {
                preparation_rows(sample, &pieces, area, area[2], identities, true)?
            } else {
                "null".into()
            };
            if cards == "null" && formation == "null" {
                return Err(invalid("garrison chess preparation grids unavailable"));
            }
            Ok(format!("{{\"hand\":{cards},\"formation\":{formation}}}"))
        }
    }

}

fn points(sample: &mut Sample<'_>, area: [u64; 8], grid: u64) -> io::Result<BTreeSet<(i32, i32)>> {
    let [address, _, _, _, class, slots, count, last] = area;
    let points = grids(sample, address, grid, class, [slots, count, last])?;
    if points.is_empty() {
        return Err(invalid("garrison chess grid not initialized"));
    }
    Ok(points.into_iter().collect())
}

fn preparation_rows(sample: &mut Sample<'_>, pieces: &[Piece], area: [u64; 8], offset: u64,
                    identities: (&Layout, u64, usize), formation: bool) -> io::Result<String> {
    let Some(rows) = sample.optional_part(|s| {
        let grid = points(s, area, offset)?;
        let pieces = pieces.iter().copied().filter(|piece| grid.contains(&(piece.x, piece.y))).collect::<Vec<_>>();
        let (squad, advanced, key_off) = identities;
        describe_pieces(s, &pieces, squad, advanced, key_off, formation)
    })? else { return Ok("null".into()) };
    Ok(format!("[{}]", rows.join(",")))
}

fn live_pieces(sample: &mut Sample<'_>, pieces: Vec<Piece>, registered: &BTreeSet<u64>,
               layout: [u64; 9]) -> io::Result<Vec<Piece>> {
    let [_, _, character, _, _, _, _, finish, dummy] = layout;
    let live: Vec<_> = pieces.into_iter().filter(|piece|
        piece.entity_uid != 0 && registered.contains(&piece.entity)).collect();
    let requests = live.iter().map(|piece| (piece.entity, (finish + 4).max(dummy + 1).max(0x26) as usize))
        .collect::<Vec<_>>();
    let mut verified = Vec::new();
    for (piece, raw) in live.into_iter().zip(sample.read(&requests)?) {
        let uid = u32::from_le_bytes(at(&raw, 0x18));
        if uid != piece.entity_uid {
            return Err(invalid("garrison character instance changed"));
        }
        if raw[0x24] == 1 && raw[0x25] == 1 && raw[dummy as usize] == 0
            && i32_at(&raw, finish as usize) == 0 && enemy_type(sample, ptr(&raw, 0), character)? {
            verified.push(piece);
        }
    }
    Ok(verified)
}

#[derive(Clone, Copy)]
struct Piece {
    id: i32,
    key: u64,
    squad: u64,
    seat: i32,
    x: i32,
    y: i32,
    direction: i32,
    entity: u64,
    entity_uid: u32,
}

fn pieces_for_seat(sample: &mut Sample<'_>, entries: &[u8], layout: &Layout, seat: i32) -> io::Result<Vec<Piece>> {
    let &[id_off, key_off, position, kind, owner, squad, entity, direction] = layout.offsets.as_slice() else {
        return Err(invalid("missing chess fields"));
    };
    let size = (entity + 16).max(layout.offsets.iter().copied().max().unwrap_or(0) + 8);
    let req = entries.chunks_exact(16).map(|row| (ptr(row, 8), size)).collect::<Vec<_>>();
    let rows = sample.read(&req)?;
    let mut pieces = Vec::new();
    let mut positions = BTreeSet::new();
    let mut identities = BTreeSet::new();
    for (entry, row) in entries.chunks_exact(16).zip(rows) {
        let y = i32_at(&row, position);
        let x = i32_at(&row, position + 4);
        let key = i32_at(entry, 0);
        // ChessMapInfo indexes the board by GridPosition.Encode, including hand slots.
        if ptr(&row, 0) != layout.class || key != position_key(x, y) || !positions.insert(key) {
            return Err(invalid("garrison chess position identity"));
        }
        if i32_at(&row, kind) != 0 || i32_at(&row, owner) != seat {
            continue;
        }
        let id = i32_at(&row, id_off);
        if !identities.insert(id) {
            return Err(invalid("garrison chess instance identity"));
        }
        pieces.push(Piece { id, key: ptr(&row, key_off), squad: ptr(&row, squad), seat, x, y,
                            direction: i32_at(&row, direction),
                            entity: ptr(&row, entity), entity_uid: u32::from_le_bytes(at(&row, entity + 8)) });
    }
    Ok(pieces)
}

fn position_key(x: i32, y: i32) -> i32 {
    (y << 16).wrapping_add(x)
}

fn deployment_pair(sample: &mut Sample<'_>, grid: (u64, usize), registry: (u64, usize))
    -> io::Result<[Vec<u8>; 2]> {
    Ok(sample.read(&[grid, registry])?.try_into().expect("two required blocks"))
}

fn deployment_inputs(sample: &mut Sample<'_>, controller: u64, area: [u64; 8], roots: [u64; 9])
    -> io::Result<(BTreeSet<(i32, i32)>, BTreeSet<u64>)> {
    let [area, _, grid_off, _, grid_class, slots, grid_count, last] = area;
    let grid_fields = [slots, grid_count, last];
    let [unit_type, array_type, _, unit_off, char_off, items, count, ..] = roots;

    // The grid and registered unit table share no pointer dependencies.
    // Each batch advances both paths by one level under the same scope.
    let [grid_ref, owner_ref] = deployment_pair(sample, (area + grid_off, 8), (controller + unit_off, 8))?;
    let grid_addr = ptr(&grid_ref, 0);
    if grid_addr == 0 {
        return Err(invalid("garrison chess grid not initialized"));
    }
    let [grid_data, owner] = deployment_pair(sample, (grid_addr, grid_set_size(grid_fields)),
                                             (ptr(&owner_ref, 0), char_off as usize + 8))?;
    let grid = GridSet::decode(&grid_data, grid_class, grid_fields)?
        .ok_or_else(|| invalid("garrison chess grid not initialized"))?;
    if ptr(&owner, 0) != unit_type {
        return Err(invalid("garrison unit registry owner"));
    }
    let [header, array] = deployment_pair(sample, (grid.slots, 0x20),
                                         (ptr(&owner, char_off as usize), count.max(items) as usize + 8))?;
    grid.check_header(&header)?;
    let count = i32_at(&array, count as usize);
    if ptr(&array, 0) != array_type || !(0..=MAX_PIECES as i32).contains(&count) {
        return Err(invalid("garrison character registry size"));
    }

    let (address, len) = grid.storage();
    let mut requests = contiguous_requests(address, len).collect::<Vec<_>>();
    if count != 0 {
        requests.push((ptr(&array, items as usize), 32 + count as usize * 8));
    }
    let mut blocks = sample.read(&requests)?;
    let registry = if count == 0 {
        BTreeSet::new()
    } else {
        let list = blocks.pop().expect("registry included");
        if ptr(&list, 0x10) != 0 || ptr(&list, 0x18) < count as u64 {
            return Err(invalid("garrison character registry shape"));
        }
        list[32..].chunks_exact(8).map(|raw| ptr(raw, 0)).collect()
    };
    let points = grid.points(&blocks.into_iter().flatten().collect::<Vec<_>>())?;
    Ok((points.into_iter().collect(), registry))
}

fn describe_pieces(sample: &mut Sample<'_>, pieces: &[Piece], squad: &Layout,
                   advanced: u64, key_off: usize, formation: bool) -> io::Result<Vec<String>> {
    let ids = sample.identifiers(&pieces.iter().map(|piece| piece.key).collect::<Vec<_>>())?;
    let addresses = pieces.iter().map(|piece| piece.squad).collect::<Vec<_>>();
    let identities = squad_identities(sample, &addresses, squad, advanced, key_off)?;
    Ok(pieces.iter().zip(ids).zip(identities).map(|((piece, id), resolved)| {
        let Piece { id: piece_id, seat, x, y, direction, entity_uid, .. } = *piece;
        let mut identity = String::new();
        if let Some((kind, character)) = resolved {
            identity = format!(",\"squadType\":{kind}");
            if let Some(key) = character {
                identity.push_str(&format!(",\"characterId\":\"{key}\""));
            }
        }
        let direction = (0..=3).contains(&direction)
            .then(|| direction.to_string()).unwrap_or_else(|| "null".into());
        if formation {
            let code = position_key(x, y);
            format!("{{\"id\":{piece_id},\"chessId\":\"{id}\",\"position\":{{\"code\":{code},\"x\":{x},\"y\":{y},\"directionCode\":{direction}}}{identity}}}")
        } else {
            format!("{{\"id\":{piece_id},\"chessId\":\"{id}\",\"seat\":{seat},\"x\":{x},\"y\":{y},\"directionCode\":{direction},\"entityUid\":{entity_uid}{identity}}}")
        }
    }).collect())
}

fn squad_identities(sample: &mut Sample<'_>, addresses: &[u64], squad: &Layout,
                    advanced: u64, key_off: usize) -> io::Result<Vec<Option<(i32, Option<String>)>>> {
    let [inst_off, type_off] = [squad.offsets[0], squad.offsets[1]];
    let requests = addresses.iter().map(|&addr| (addr, inst_off.max(type_off) + 8)).collect::<Vec<_>>();
    let squads = sample.auxiliary(&requests)?;
    let char_req = squads.iter().map(|entry| {
        let addr = entry.as_ref().filter(|row| ptr(row, 0) == squad.class)
            .map_or(0, |row| ptr(row, inst_off));
        (addr, key_off + 8)
    }).collect::<Vec<_>>();
    let actual = sample.auxiliary(&char_req)?;
    let keys: Vec<_> = actual.iter().map(|row| {
        row.as_ref().filter(|row| ptr(row, 0) == advanced)
            .map_or(0, |row| ptr(row, key_off))
    }).collect();
    let actual_ids = optional_ids(sample, &keys)?;
    Ok(squads.into_iter().zip(actual_ids).map(|(row, character)| {
        let row = row.filter(|row| ptr(row, 0) == squad.class)?;
        let kind = i32_at(&row, type_off);
        (0..=4).contains(&kind).then_some((kind, character))
    }).collect())
}

fn optional_ids(sample: &mut Sample<'_>, addresses: &[u64]) -> io::Result<Vec<Option<String>>> {
    let existing: BTreeSet<_> = addresses.iter().copied().filter(|&addr| addr >= 0x10000).collect();
    let requests: Vec<_> = existing.into_iter().collect();
    let names = match sample.identifiers(&requests) {
        Ok(result) => result.into_iter().map(Some).collect(),
        Err(error) if error.kind() == io::ErrorKind::InvalidData => {
            // An unreadable identity must not hide otherwise valid hand or deployment entries.
            requests.iter().map(|&address| match sample.identifiers(&[address]) {
                Ok(mut result) => Ok(result.pop()),
                Err(error) if error.kind() == io::ErrorKind::InvalidData => Ok(None),
                Err(error) => Err(error),
            }).collect::<io::Result<Vec<_>>>()?
        }
        Err(error) => return Err(error),
    };
    let by_address: std::collections::BTreeMap<_, _> = requests.into_iter().zip(names).collect();
    Ok(addresses.iter().map(|address| by_address.get(address).cloned().flatten()).collect())
}
