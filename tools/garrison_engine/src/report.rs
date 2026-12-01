use super::{list_array, pairs, pointer_array, Layouts, SceneScope, PREPARATION};
use crate::battle::layout;
use crate::shop::{i32_at, ptr, Layout, Sample};
use crate::wire::invalid;
use std::cell::{Cell, Ref, RefCell};
use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::time::{Duration, Instant};

const REPORT_INTERVAL: Duration = Duration::from_millis(350);
const MAX_ESCAPES: usize = 256;
const MAX_BOSS_BOARD: usize = 128;

pub(crate) struct Report {
    root: Option<[u64; 4]>,
    manager: Layout,
    center: Layout,
    cost: DeferredLayout,
    help: DeferredLayout,
    escaped: DeferredLayout,
    boss: DeferredLayout,
    status: DeferredLayout,
    boss_item: DeferredLayout,
    player_status: DeferredLayout,
    help_players: DeferredLayout,
    escape_details: DeferredLayout,
    center_settlement: DeferredLayout,
    settlement: DeferredLayout,
    settled_boss: DeferredLayout,
    scene_settlement: DeferredLayout,
    settlement_wrapper: DeferredLayout,
    settlement_data: DeferredLayout,
    settlement_record: DeferredLayout,
    self_map: DeferredLayout,
    self_dictionary: DeferredLayout,
    self_status: DeferredLayout,
    center_self_data: DeferredLayout,
    self_data: DeferredLayout,
    self_enemy: DeferredLayout,
    started_self_round: Cell<Option<(u64, i32, i32)>>,
    last_sample: Cell<Option<(SceneScope, Instant)>>,
}

impl Report {
    pub(crate) fn read(input: &mut impl Iterator<Item = io::Result<String>>) -> io::Result<Self> {
        Ok(Self {
            root: layout(input, &[0, 1, 2, 3])?,
            manager: Layout::read(input, 3, true)?,
            center: Layout::read(input, 7, true)?,
            cost: DeferredLayout::read(input, "Dictionary`2", "System.Collections.Generic",
                                       &["_entries", "_count", "_freeCount"])?,
            help: DeferredLayout::autochess(input, "HelpBattleData", &["escapedEnemyInfos"])?,
            escaped: DeferredLayout::autochess(input, "EscapedEnemyInfo", &["uidIndex", "isToken", "killedByPlayer"])?,
            boss: DeferredLayout::autochess(input, "BossBattleData", &["bossHp"])?,
            status: DeferredLayout::autochess(input, "AutoChessBattleStatusDataModel", &["<bossDamageList>k__BackingField"])?,
            boss_item: DeferredLayout::autochess(input, "AutoChessBossDamageDataItemModel", &["uidIndex", "chessId", "damage"])?,
            player_status: DeferredLayout::autochess(input, "RunTimeScenePlayerStatus", &["index", "bossDamage"])?,
            help_players: DeferredLayout::late("HelpBattleData", AUTOCHESS_NAMESPACE, &["players"]),
            escape_details: DeferredLayout::late("EscapedEnemyInfo", AUTOCHESS_NAMESPACE, &[])
                .with_enemy_info(&["enemyId", "isSpecial", "effectInstId"]),
            center_settlement: DeferredLayout::late("AutoChessDataCenter", CENTER_NAMESPACE, &["settleDataModel"]),
            settlement: DeferredLayout::late("AutoChessSettleDataModel", AUTOCHESS_NAMESPACE,
                                               &["<endingStatus>k__BackingField", "normBossModel", "hideBossModel"]),
            settled_boss: DeferredLayout::late("AutoChessSettleBossModel", AUTOCHESS_NAMESPACE,
                                                &["<bossId>k__BackingField", "<enemyId>k__BackingField",
                                                  "<isDead>k__BackingField", "<isHidden>k__BackingField"]),
            scene_settlement: DeferredLayout::late("AutoChessBattleSceneData", "Torappu.UI.AutoChess", &["settleData"]),
            settlement_wrapper: DeferredLayout::late("AutoChessBattleSceneSettleData", "", &["data"]),
            settlement_data: DeferredLayout::late("SettleData", AUTOCHESS_NAMESPACE,
                                                   &["isInSettle", "settleState", "bossSettleRecords"]),
            settlement_record: DeferredLayout::late("BossSettleRecord", "", &["bossId", "isDead", "isHidden"]),
            self_map: DeferredLayout::late("AutoChessBattleStatusDataModel", AUTOCHESS_NAMESPACE,
                                           &["m_selfBattleStatusInfo"]),
            self_dictionary: DeferredLayout::late("Dictionary`2", "System.Collections.Generic",
                                                  &["_entries", "_count", "_freeCount"]),
            self_status: DeferredLayout::late("SelfBattleRoundStatus", "",
                                                &["<enemyCntInTotal>k__BackingField", "<battleFinished>k__BackingField",
                                                  "<enemyKilledCnt>k__BackingField", "<enemyEscapedCnt>k__BackingField",
                                                  "enemyEscapedInstIds", "enemyEscapedTokenInstIds"]),
            center_self_data: DeferredLayout::late("AutoChessDataCenter", CENTER_NAMESPACE,
                                                    &["<selfBattleData>k__BackingField"]),
            self_data: DeferredLayout::late("SelfBattleData", AUTOCHESS_NAMESPACE, &["battleData"]),
            self_enemy: DeferredLayout::late("SelfEnemyInfo", AUTOCHESS_NAMESPACE, &["actionIndex"])
                .with_enemy_info(&["instId", "enemyId", "isSpecial", "effectInstId"]),
            started_self_round: Cell::default(),
            last_sample: Cell::default(),
        })
    }

    pub(crate) fn capture(&self, sample: &mut Sample<'_>, context: &Layouts, scene: &[u8],
                          scene_layout: &Layout, scope: SceneScope, names: &[String],
                          self_seat: Option<i32>) -> io::Result<String> {
        let self_round = self_seat.filter(|&seat| seat_valid(seat))
            .map(|seat| (scope.address, scope.round, seat));
        if self.started_self_round.get() != self_round {
            self.started_self_round.set(None);
        }
        let numbered_round = (1..=99).contains(&scope.round);
        if !numbered_round && !(scope.phase == 8 && scope.round == 0) {
            return Ok("null".into());
        }
        let prep = PREPARATION.contains(&scope.phase) && scope.round > 1;
        let boss = matches!(scope.phase, 6 | 104);
        let settlement = matches!(scope.phase, 7 | 8);
        if !(prep || boss || settlement || matches!(scope.phase, 4 | 5)) {
            return Ok("null".into());
        }
        let now = Instant::now();
        if self.last_sample.get().is_some_and(|(last, at)| last == scope && now.duration_since(at) < REPORT_INTERVAL) {
            return Ok("null".into());
        }
        self.last_sample.set(Some((scope, now)));
        // These counters belong to the synchronized round state. Only the combat
        // entities have a fixed simulation frame, so report evidence is phase-scoped.
        let report = |sample: &mut Sample<'_>, read: &dyn Fn(&mut Sample<'_>, u64, &[u8]) -> io::Result<String>| {
            sample.optional(|s| {
                let (address, center) = self.center_for(s, scope, names)?;
                read(s, address, &center)
            })
        };
        if prep {
            let cost = report(sample, &|s, _, center| self.costs(s, ptr(center, self.center.offsets[3])))?;
            Ok(format!("{{\"hpCosts\":{cost}}}"))
        } else if matches!(scope.phase, 4 | 5) {
            let mut self_battle = "null".into();
            if let Some(key @ (_, _, seat)) = self_round {
                let started = self.started_self_round.get() == Some(key);
                if scope.phase == 4 || started {
                    let underway = Cell::new(false);
                    self_battle = report(sample, &|s, address, center| {
                        let value = self.self_battle(s, address, ptr(center, self.center.offsets[6]), seat,
                                                     started, scope.phase == 5)?;
                        underway.set(value.0);
                        Ok(value.1)
                    })?;
                    if underway.get() && self_battle != "null" {
                        self.started_self_round.set(Some(key));
                    }
                }
            }
            if scope.phase == 4 {
                return Ok(format!("{{\"selfBattle\":{self_battle}}}"));
            }
            let help = report(sample, &|s, _, center| self.help(s, ptr(center, self.center.offsets[4])))?;
            let evidence = if help == "null" { "\"escapes\":null,\"escapeContext\":null" } else { &help };
            Ok(format!("{{{evidence},\"selfBattle\":{self_battle}}}"))
        } else if boss {
            let hp = report(sample, &|s, _, center| self.boss_hp(s, ptr(center, self.center.offsets[5])))?;
            let board = report(sample, &|s, _, center| self.board(s, ptr(center, self.center.offsets[6])))?;
            Ok(format!("{{\"bossHp\":{hp},\"bossBoard\":{board}}}"))
        } else {
            let damage = if numbered_round {
                sample.optional(|s| self.damage(s, context, ptr(scene, scene_layout.offsets[4])))?
            } else {
                "null".into()
            };
            let outcome = sample.optional(|s| self.settlement(s, scope, names))?;
            Ok(format!("{{\"bossDamage\":{damage},\"settlement\":{outcome}}}"))
        }
    }

    fn center_for(&self, sample: &mut Sample<'_>, scope: SceneScope, names: &[String]) -> io::Result<(u64, Vec<u8>)> {
        let [owner, area, center, scene] = self.root.ok_or_else(|| invalid("missing report binding"))?;
        if scene != scope.address {
            return Err(invalid("report scene changed"));
        }
        let manager = sample.object(owner, &self.manager)?;
        if ptr(&manager, self.manager.offsets[0]) != area || ptr(&manager, self.manager.offsets[1]) != center
            || (names[2].starts_with("mode_multi_") && i32_at(&manager, self.manager.offsets[2]) != scope.phase) {
            return Err(invalid("report manager identity changed"));
        }
        let data = sample.object(center, &self.center)?;
        let positions = &self.center.offsets;
        let round = i32_at(&data, positions[0]);
        if round != scope.round && !(scope.phase == 8 && scope.round == 0 && (1..=99).contains(&round)) {
            return Err(invalid("report scope changed"));
        }
        let keys = sample.identifiers(&[ptr(&data, positions[1]), ptr(&data, positions[2])])?;
        if keys[0] != names[0] || keys[1] != names[2] {
            return Err(invalid("report stage changed"));
        }
        Ok((center, data))
    }

    fn costs(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<String> {
        let layout = self.cost.resolve(sample, source)?;
        let mut costs = BTreeMap::new();
        let (rows, len) = dictionary_rows(sample, source, &layout, 16)?;
        for item in rows.chunks_exact(16).filter(|row| i32_at(row, 0) >= 0) {
            let seat = i32_at(item, 8);
            let cost = i32_at(item, 12);
            if !seat_valid(seat) || cost < 0 || costs.insert(seat, cost).is_some() {
                return Err(invalid("report cost entry"));
            }
        }
        if costs.len() != len {
            return Err(invalid("report cost dictionary length"));
        }
        Ok(seat_values(costs))
    }

    fn escapes(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<String> {
        let layout = self.help.resolve(sample, source)?;
        let help = sample.object(source, &layout)?;
        let list = list_array(sample, ptr(&help, layout.offsets[0]), 8, MAX_ESCAPES)?;
        let addresses = pointer_array(&list);
        let Some(&first) = addresses.first() else { return Ok("[]".into()); };
        let layout = self.escaped.resolve(sample, first)?;
        let objects = sample.objects(&addresses, &layout)?;
        let details = sample.optional_part(|s| self.escape_details(s, &addresses))?;
        let offsets = &layout.offsets;
        let mut result = Vec::new();
        for (index, raw) in objects.iter().enumerate() {
            let instance = i32_at(&raw, offsets[0]);
            let owner = i32_at(&raw, offsets[1]);
            let token = raw[offsets[2]];
            let killer = i32_at(&raw, offsets[3]);
            if instance <= 0 || !seat_valid(owner) || token > 1 || !(-1..=4).contains(&killer) {
                return Err(invalid("report escape identity"));
            }
            let detail = details.as_ref().map_or("", |rows| rows[index].as_str());
            result.push(format!("{{\"instance\":{instance},\"owner\":{owner},\"token\":{},\"killer\":{killer}{detail}}}", token == 1));
        }
        Ok(format!("[{}]", result.join(",")))
    }

    fn help(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<String> {
        let items = sample.optional_part(|s| self.escapes(s, source))?;
        let participants = sample.optional_part(|s| self.help_players(s, source))?;
        let items = items.as_deref().unwrap_or("null");
        let participants = participants.as_deref().unwrap_or("null");
        Ok(format!("\"escapes\":{items},\"escapeContext\":{{\"participants\":{participants},\"items\":{items}}}"))
    }

    fn help_players(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<String> {
        let layout = self.help_players.resolve(sample, source)?;
        let model = sample.object(source, &layout)?;
        let seats = int_list(sample, ptr(&model, layout.offsets[0]), 4)?;
        if seats.iter().any(|&seat| !seat_valid(seat)) {
            return Err(invalid("report invalid help seat"));
        }
        Ok(number_array(&seats))
    }

    fn escape_details(&self, sample: &mut Sample<'_>, addresses: &[u64]) -> io::Result<Vec<String>> {
        let layout = self.escape_details.resolve(sample, addresses[0])?;
        let rows = sample.objects(addresses, &layout)?;
        let [id_offset, special_offset, effect_offset] = layout.offsets.as_slice() else {
            return Err(invalid("report escape detail layout"));
        };
        let identifiers = optional_identifiers(sample, &rows, *id_offset)?;
        rows.iter().zip(identifiers).map(|(raw, id)| {
            let special = flag(raw, *special_offset)?;
            let effect = i32_at(raw, *effect_offset);
            let id = id.map_or_else(|| "null".into(), |value| format!("\"{value}\""));
            Ok(format!(",\"enemyId\":{id},\"isSpecial\":{special},\"effectInstanceId\":{effect}"))
        }).collect()
    }

    fn self_battle(&self, sample: &mut Sample<'_>, center: u64, source: u64,
                   seat: i32, started: bool, help_phase: bool) -> io::Result<(bool, String)> {
        let layout = self.self_map.resolve(sample, source)?;
        let model = sample.object(source, &layout)?;
        let dictionary = ptr(&model, layout.offsets[0]);
        let layout = self.self_dictionary.resolve(sample, dictionary)?;
        let (rows, len) = dictionary_rows(sample, dictionary, &layout, 24)?;
        let mut seats = BTreeMap::new();
        for row in rows.chunks_exact(24).filter(|row| i32_at(row, 0) >= 0) {
            let seat = i32_at(row, 8);
            if !seat_valid(seat) || seats.insert(seat, ptr(row, 16)).is_some() {
                return Err(invalid("report invalid self battle seat"));
            }
        }
        if seats.len() != len {
            return Err(invalid("report self battle dictionary length"));
        }
        let address = *seats.get(&seat).ok_or_else(|| invalid("report missing home battle status"))?;
        let layout = self.self_status.resolve(sample, address)?;
        let raw = sample.object(address, &layout)?;
        let offsets = &layout.offsets;
        let finished = flag(&raw, offsets[1])?;
        // The next round's server phase can change before OnBattlePreStart
        // resets the old native status object. A finished object is scoped
        // only after we observed this round actually start.
        if (finished && !started) || (!finished && help_phase) {
            return Ok((false, "null".into()));
        }
        let (total, killed, escaped) = (i32_at(&raw, offsets[0]), i32_at(&raw, offsets[2]),
                                        i32_at(&raw, offsets[3]));
        if [total, killed, escaped].iter().any(|&value| value < 0) {
            return Err(invalid("report invalid self battle totals"));
        }
        let ids = sample.optional_part(|s| int_list(s, ptr(&raw, offsets[4]), MAX_ESCAPES))?;
        let tokens = sample.optional_part(|s| int_list(s, ptr(&raw, offsets[5]), MAX_ESCAPES))?;
        let enemies = match ids.as_deref() {
            Some([]) => "[]".into(),
            Some(ids) if finished => sample.optional_part(|s| self.escaped_enemies(s, center, seat, ids))?
                .unwrap_or_else(|| "null".into()),
            _ => "null".into(),
        };
        let ids = ids.as_deref().map_or_else(|| "null".into(), number_array);
        let tokens = tokens.as_deref().map_or_else(|| "null".into(), number_array);
        Ok((!finished, format!("{{\"seat\":{seat},\"finished\":{finished},\"total\":{total},\"killed\":{killed},\"escaped\":{escaped},\"escapedIds\":{ids},\"escapedTokenIds\":{tokens},\"escapedEnemies\":{enemies}}}")))
    }

    fn escaped_enemies(&self, sample: &mut Sample<'_>, center: u64, seat: i32, ids: &[i32]) -> io::Result<String> {
        let layout = self.center_self_data.resolve(sample, center)?;
        let data = sample.object(center, &layout)?;
        let source = ptr(&data, layout.offsets[0]);
        let layout = self.self_data.resolve(sample, source)?;
        let data = sample.object(source, &layout)?;
        let players = pairs(sample, ptr(&data, layout.offsets[0]))?;
        let list = players.get(&seat).ok_or_else(|| invalid("report missing home battle plan"))?;
        let array = list_array(sample, *list, 8, MAX_ESCAPES)?;
        let addresses = pointer_array(&array);
        let first = *addresses.first().ok_or_else(|| invalid("report empty home battle plan"))?;
        let layout = self.self_enemy.resolve(sample, first)?;
        let [instance_offset, enemy_offset, special_offset, effect_offset, action_offset] = layout.offsets.as_slice() else {
            return Err(invalid("report self enemy layout"));
        };
        let wanted = ids.iter().copied().collect::<BTreeSet<_>>();
        let mut selected = BTreeMap::new();
        for row in sample.objects(&addresses, &layout)? {
            let instance = i32_at(&row, *instance_offset);
            if wanted.contains(&instance) && selected.insert(instance, row).is_some() {
                return Err(invalid("report duplicated self enemy identity"));
            }
        }
        let (instances, rows): (Vec<_>, Vec<_>) = selected.into_iter().unzip();
        let identifiers = optional_identifiers(sample, &rows, *enemy_offset)?;
        let mut result = Vec::new();
        for ((instance, row), enemy_id) in instances.into_iter().zip(rows).zip(identifiers) {
            let Some(enemy_id) = enemy_id else { continue; };
            let action = i32_at(&row, *action_offset);
            let action = if action >= 0 { action.to_string() } else { "null".into() };
            let effect = i32_at(&row, *effect_offset);
            let special = flag(&row, *special_offset)?;
            result.push(format!("{{\"instance\":{instance},\"enemyId\":\"{enemy_id}\",\"actionIndex\":{action},\"isSpecial\":{special},\"effectInstanceId\":{effect}}}"));
        }
        Ok(format!("[{}]", result.join(",")))
    }

    fn settlement(&self, sample: &mut Sample<'_>, scope: SceneScope, names: &[String]) -> io::Result<String> {
        let model = sample.optional_part(|s| {
            let (address, data) = self.center_for(s, scope, names)?;
            self.settlement_details(s, address, i32_at(&data, self.center.offsets[0]))
        })?;
        let synchronized = sample.optional_part(|s| self.synchronized_settlement(s, scope.address))?;
        if model.is_none() && synchronized.is_none() {
            return Ok("null".into());
        }
        let state = synchronized.as_ref().and_then(|value| value.state);
        let terminal = if state.is_some() { "true" } else if synchronized.is_some() { "false" } else { "null" };
        let round = round_json(model.as_ref().map_or(scope.round, |value| value.round));
        let mut ending = model.as_ref().map(|value| value.ending);
        let mut complete = model.as_ref().is_some_and(|value| value.complete);
        let mut source = if model.is_some() { "\"derived\"" } else { "null" };
        let known_bosses = model.map_or_else(Vec::new, |value| value.bosses);
        let bosses = if let Some(mut native) = synchronized.and_then(|value| value.bosses) {
            // The scene is updated before the local derived model. Trust the
            // synchronized identities/results and enrich only exact matches.
            for boss in &mut native {
                boss.enemy_id = known_bosses.iter()
                    .find(|known| known.id == boss.id && known.hidden == boss.hidden)
                    .and_then(|known| known.enemy_id.clone());
            }
            ending = state.map(|state| native_ending_status(state, &native));
            complete = true;
            source = "\"synchronized\"";
            native
        } else {
            if state == Some(0) {
                complete &= ending == Some(4);
                ending = Some(4);
            } else if state == Some(1) && ending == Some(4) {
                complete = false;
                ending = None;
            }
            known_bosses
        };
        let bosses = bosses.into_iter().map(SettledBoss::json).collect::<Vec<_>>().join(",");
        let ending = optional_number(ending);
        let state = optional_number(state);
        Ok(format!("{{\"round\":{round},\"endingStatus\":{ending},\"bosses\":[{bosses}],\"bossesComplete\":{complete},\"bossesSource\":{source},\"terminal\":{terminal},\"settleState\":{state}}}"))
    }

    fn synchronized_settlement(&self, sample: &mut Sample<'_>, scene: u64) -> io::Result<SynchronizedSettlement> {
        let layout = self.scene_settlement.resolve(sample, scene)?;
        let raw = sample.object(scene, &layout)?;
        let address = ptr(&raw, layout.offsets[0]);
        let layout = self.settlement_wrapper.resolve(sample, address)?;
        let raw = sample.object(address, &layout)?;
        let address = ptr(&raw, layout.offsets[0]);
        let layout = self.settlement_data.resolve(sample, address)?;
        let raw = sample.object(address, &layout)?;
        if !flag(&raw, layout.offsets[0])? {
            return Ok(SynchronizedSettlement { state: None, bosses: None });
        }
        // Scene SettleData is populated only from the actual synchronized
        // settlement record. The center's derived Boss result alone does
        // not establish that the match is terminal.
        let state = i32_at(&raw, layout.offsets[1]);
        if !(0..=1).contains(&state) {
            return Err(invalid("report invalid settlement state"));
        }
        let bosses = sample.optional_part(|s| self.synchronized_bosses(s, ptr(&raw, layout.offsets[2])))?;
        Ok(SynchronizedSettlement { state: Some(state), bosses })
    }

    fn synchronized_bosses(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<Vec<SettledBoss>> {
        let array = list_array(sample, source, 8, 2)?;
        let addresses = pointer_array(&array);
        let Some(&first) = addresses.first() else { return Ok(Vec::new()) };
        let layout = self.settlement_record.resolve(sample, first)?;
        let rows = sample.objects(&addresses, &layout)?;
        let offsets = &layout.offsets;
        let ids = sample.identifiers(&rows.iter().map(|row| ptr(row, offsets[0])).collect::<Vec<_>>())?;
        let mut bosses = BTreeMap::new();
        for (row, id) in rows.iter().zip(ids) {
            let defeated = flag(row, offsets[1])?;
            let hidden = flag(row, offsets[2])?;
            let boss = SettledBoss { id, enemy_id: None, defeated, hidden };
            if bosses.insert(hidden, boss).is_some() {
                return Err(invalid("report duplicate synchronized boss role"));
            }
        }
        Ok(bosses.into_values().collect())
    }

    fn settlement_details(&self, sample: &mut Sample<'_>, center: u64, round: i32) -> io::Result<ModelSettlement> {
        let layout = self.center_settlement.resolve(sample, center)?;
        let data = sample.object(center, &layout)?;
        let source = ptr(&data, layout.offsets[0]);
        let layout = self.settlement.resolve(sample, source)?;
        let data = sample.object(source, &layout)?;
        let ending = i32_at(&data, layout.offsets[0]);
        if !(1..=4).contains(&ending) {
            return Err(invalid("report native settlement not ready"));
        }
        let normal = sample.optional_part(|s| self.settled_boss(s, ptr(&data, layout.offsets[1]), false))?;
        let hidden = sample.optional_part(|s| self.settled_boss(s, ptr(&data, layout.offsets[2]), true))?;
        let complete = normal.is_some() && hidden.is_some();
        let bosses = [normal, hidden].into_iter().flatten().flatten().collect();
        Ok(ModelSettlement { round, ending, complete, bosses })
    }

    fn settled_boss(&self, sample: &mut Sample<'_>, source: u64, hidden: bool) -> io::Result<Option<SettledBoss>> {
        if source == 0 {
            return Ok(None);
        }
        let layout = self.settled_boss.resolve(sample, source)?;
        let raw = sample.object(source, &layout)?;
        let offsets = &layout.offsets;
        let boss_id = ptr(&raw, offsets[0]);
        if boss_id == 0 || i32_at(&sample.one(boss_id, 0x14)?, 0x10) == 0 {
            return Ok(None);
        }
        let id = sample.identifiers(&[boss_id])?.remove(0);
        let defeated = flag(&raw, offsets[2])?;
        if flag(&raw, offsets[3])? != hidden {
            return Err(invalid("report settlement boss role"));
        }
        let enemy_id = ptr(&raw, offsets[1]);
        let enemy_id = sample.optional_part(|s| s.identifiers(&[enemy_id]))?
            .and_then(|ids| ids.into_iter().next());
        Ok(Some(SettledBoss { id, enemy_id, defeated, hidden }))
    }

    fn boss_hp(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<String> {
        let layout = self.boss.resolve(sample, source)?;
        let boss = sample.object(source, &layout)?;
        let hp = i32_at(&boss, layout.offsets[0]);
        Ok(if hp > 0 { hp.to_string() } else { "null".into() })
    }

    fn board(&self, sample: &mut Sample<'_>, source: u64) -> io::Result<String> {
        let layout = self.status.resolve(sample, source)?;
        let model = sample.object(source, &layout)?;
        let list = list_array(sample, ptr(&model, layout.offsets[0]), 8, MAX_BOSS_BOARD)?;
        let addresses = pointer_array(&list);
        let Some(&first) = addresses.first() else { return Ok("[]".into()); };
        let layout = self.boss_item.resolve(sample, first)?;
        let rows = sample.objects(&addresses, &layout)?;
        let mut result = Vec::new();
        let [seat, identifier, damage] = layout.offsets.as_slice() else {
            return Err(invalid("report boss board layout"));
        };
        for raw in rows {
            let (seat, identifier, damage) = (i32_at(&raw, *seat), i32_at(&raw, *identifier), i32_at(&raw, *damage));
            if !seat_valid(seat) || identifier < 0 || damage < 0 {
                return Err(invalid("report boss board identity"));
            }
            result.push(format!("{{\"player\":{seat},\"identifier\":{identifier},\"damage\":{damage}}}"));
        }
        Ok(format!("[{}]", result.join(",")))
    }

    fn damage(&self, sample: &mut Sample<'_>, context: &Layouts, source: u64) -> io::Result<String> {
        let players = context.runtime(sample, source)?;
        let addresses = players.values().map(|raw| ptr(raw, context.0[8].offsets[1])).collect::<Vec<_>>();
        let Some(&first) = addresses.first() else { return Ok("{}".into()); };
        let layout = self.player_status.resolve(sample, first)?;
        let rows = sample.objects(&addresses, &layout)?;
        let mut totals = BTreeMap::new();
        for ((seat, _), raw) in players.into_iter().zip(rows) {
            let damage = i32_at(&raw, layout.offsets[1]);
            if i32_at(&raw, layout.offsets[0]) != seat || !seat_valid(seat) || damage < 0 {
                return Err(invalid("report boss settlement seat"));
            }
            totals.insert(seat, damage);
        }
        Ok(seat_values(totals))
    }
}

struct ModelSettlement {
    round: i32,
    ending: i32,
    complete: bool,
    bosses: Vec<SettledBoss>,
}

struct SynchronizedSettlement {
    state: Option<i32>,
    bosses: Option<Vec<SettledBoss>>,
}

struct SettledBoss {
    id: String,
    enemy_id: Option<String>,
    defeated: bool,
    hidden: bool,
}

impl SettledBoss {
    fn json(self) -> String {
        let enemy_id = self.enemy_id.map_or_else(|| "null".into(), |id| format!("\"{id}\""));
        format!("{{\"bossId\":\"{}\",\"enemyId\":{enemy_id},\"defeated\":{},\"hidden\":{}}}",
                self.id, self.defeated, self.hidden)
    }
}

fn native_ending_status(state: i32, bosses: &[SettledBoss]) -> i32 {
    if state == 0 {
        return 4; // GAME_OVER
    }
    match bosses.iter().find(|boss| boss.hidden) {
        Some(boss) if boss.defeated => 3, // HIDE_BOSS_WIN
        Some(_) => 2,                   // HIDE_BOSS_FAIL
        None => 1,                      // NORM_BOSS_WIN
    }
}

const AUTOCHESS_NAMESPACE: &str = "Torappu.Battle.AutoChess";
const CENTER_NAMESPACE: &str = "Torappu.Battle.DataCenter";
const DESCRIPTOR_SIZE: usize = 0x20;
const MAX_FIELD_NAME: usize = 64;

pub(crate) struct DeferredLayout {
    layout: RefCell<Layout>,
    name: &'static str,
    namespace: &'static str,
    fields: &'static [&'static str],
    inherited: &'static [&'static str],
}

impl DeferredLayout {
    fn read(input: &mut impl Iterator<Item = io::Result<String>>, name: &'static str,
            namespace: &'static str, fields: &'static [&'static str]) -> io::Result<Self> {
        let mut binding = Self::late(name, namespace, fields);
        if name == "EscapedEnemyInfo" {
            binding.inherited = &["instId"];
        }
        binding.layout.replace(Layout::read(input, fields.len() + binding.inherited.len(), true)?);
        Ok(binding)
    }

    fn autochess(input: &mut impl Iterator<Item = io::Result<String>>, name: &'static str,
                 fields: &'static [&'static str]) -> io::Result<Self> {
        Self::read(input, name, AUTOCHESS_NAMESPACE, fields)
    }

    pub(crate) fn late(name: &'static str, namespace: &'static str, fields: &'static [&'static str]) -> Self {
        Self { layout: RefCell::default(), name, namespace, fields, inherited: &[] }
    }

    fn with_enemy_info(mut self, fields: &'static [&'static str]) -> Self {
        self.inherited = fields;
        self
    }

    pub(crate) fn resolve(&self, sample: &mut Sample<'_>, object: u64) -> io::Result<Ref<'_, Layout>> {
        if self.layout.borrow().class == 0 {
            // Optional types can first become reachable in later phases. Resolve
            // from that concrete object once and avoid another heap scan.
            let class = ptr(&sample.one(object, 8)?, 0);
            let metadata = class_metadata(sample, class, self.name, self.namespace)?;
            let mut offsets = Vec::new();
            if !self.inherited.is_empty() {
                let parent = ptr(&metadata, 0x58);
                let metadata = class_metadata(sample, parent, "EnemyInfo", self.namespace)?;
                offsets = metadata_fields(sample, parent, &metadata, self.inherited, 24)?;
            }
            if !self.fields.is_empty() {
                let budget = if self.name == "AutoChessDataCenter" { 48 } else { 24 };
                offsets.extend(metadata_fields(sample, class, &metadata, self.fields, budget)?);
            }
            self.layout.replace(Layout { class, offsets });
        }
        Ok(self.layout.borrow())
    }
}

fn class_metadata(sample: &mut Sample<'_>, class: u64, name: &str, namespace: &str) -> io::Result<Vec<u8>> {
    let raw = sample.one(class, 0x90)?;
    if ptr(&raw, 0x78) != class {
        return Err(invalid("report class metadata identity"));
    }
    let namespace_ptr = ptr(&raw, 0x18);
    let mut requests = vec![(ptr(&raw, 0x10), name.len() + 1)];
    if namespace_ptr != 0 || !namespace.is_empty() {
        requests.push((namespace_ptr, namespace.len() + 1));
    }
    let names = sample.read(&requests)?;
    if c_string(&names[0]) != name.as_bytes()
        || names.get(1).is_some_and(|value| c_string(value) != namespace.as_bytes()) {
        return Err(invalid("report class name changed"));
    }
    Ok(raw)
}

fn metadata_fields(sample: &mut Sample<'_>, class: u64, metadata: &[u8], fields: &[&str],
                   budget: usize) -> io::Result<Vec<usize>> {
    let raw = sample.one(ptr(metadata, 0x80), budget * DESCRIPTOR_SIZE)?;
    let descriptors = raw.chunks_exact(DESCRIPTOR_SIZE).take_while(|row| ptr(row, 0x10) == class).collect::<Vec<_>>();
    let names = sample.read(&descriptors.iter().map(|row| (ptr(row, 0), MAX_FIELD_NAME)).collect::<Vec<_>>())?;
    fields.iter().map(|field| {
        let descriptor = descriptors.iter().zip(&names).find_map(|(row, name)|
            (c_string(name) == field.as_bytes()).then_some(*row));
        let offset = i32_at(descriptor.ok_or_else(|| invalid("missing report field"))?, 0x18);
        if !(0x10..0x200).contains(&offset) {
            return Err(invalid("invalid report offset"));
        }
        Ok(offset as usize)
    }).collect()
}

fn c_string(raw: &[u8]) -> &[u8] {
    raw.split(|byte| *byte == 0).next().unwrap_or_default()
}

fn seat_valid(seat: i32) -> bool {
    (1..=4).contains(&seat)
}

pub(crate) fn dictionary_rows(sample: &mut Sample<'_>, source: u64, layout: &Layout, stride: usize) -> io::Result<(Vec<u8>, usize)> {
    let header = sample.object(source, layout)?;
    let offsets = &layout.offsets;
    let count = i32_at(&header, offsets[1]);
    let free = i32_at(&header, offsets[2]);
    if !(0..=8).contains(&count) || !(0..=count).contains(&free) {
        return Err(invalid("report dictionary count"));
    }
    if count == 0 {
        return Ok((Vec::new(), 0));
    }
    let array = sample.one(ptr(&header, offsets[0]), 0x20 + stride * count as usize)?;
    if ptr(&array, 0x10) != 0 || !(count as u64..=32).contains(&ptr(&array, 0x18)) {
        return Err(invalid("report dictionary backing"));
    }
    Ok((array[0x20..].to_vec(), (count - free) as usize))
}

fn int_list(sample: &mut Sample<'_>, source: u64, max: usize) -> io::Result<Vec<i32>> {
    let array = list_array(sample, source, 4, max)?;
    let mut seen = BTreeSet::new();
    let values = array.chunks_exact(4).map(|item| i32_at(item, 0)).collect::<Vec<_>>();
    if values.iter().any(|&value| value < 0 || !seen.insert(value)) {
        return Err(invalid("report invalid integer list"));
    }
    Ok(values)
}

fn number_array(values: &[i32]) -> String {
    format!("[{}]", values.iter().map(i32::to_string).collect::<Vec<_>>().join(","))
}

fn round_json(round: i32) -> String {
    optional_number((1..=99).contains(&round).then_some(round))
}

fn optional_number(value: Option<i32>) -> String {
    value.map_or_else(|| "null".into(), |value| value.to_string())
}

fn flag(raw: &[u8], offset: usize) -> io::Result<bool> {
    match raw[offset] {
        0 => Ok(false),
        1 => Ok(true),
        _ => Err(invalid("report invalid boolean")),
    }
}

fn optional_identifiers(sample: &mut Sample<'_>, rows: &[Vec<u8>], offset: usize) -> io::Result<Vec<Option<String>>> {
    let addresses = rows.iter().enumerate().filter_map(|(index, row)| {
        let address = ptr(row, offset);
        (address != 0).then_some((index, address))
    }).collect::<Vec<_>>();
    let mut result = vec![None; rows.len()];
    if let Some(values) = sample.optional_part(|s| {
        s.identifiers(&addresses.iter().map(|&(_, address)| address).collect::<Vec<_>>())
    })? {
        for ((index, _), value) in addresses.into_iter().zip(values) {
            result[index] = Some(value);
        }
    }
    Ok(result)
}

fn seat_values(values: BTreeMap<i32, i32>) -> String {
    let entries = values.into_iter().map(|(seat, value)| format!("\"{seat}\":{value}"))
        .collect::<Vec<_>>().join(",");
    format!("{{{entries}}}")
}
