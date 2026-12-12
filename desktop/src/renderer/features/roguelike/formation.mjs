import {reportDiagnostic, requestJson} from '../../shared/api/diagnostics.mjs';
import {acquireResourceCatalog} from '../../shared/resources/catalog.mjs';
import {jsonPeak,metadataKey,MiB,resourceMetadata} from '../../shared/resources/metadataCache.mjs';
import {professions} from '../deployment-planner/model.mjs';
import {addPortrait, addSkillIcon} from '../deployment-planner/toolbox.mjs';

const operatorLimit = 2 * MiB;
export async function acquireOperatorCatalog(snapshot = null) {
  const key = metadataKey('operators',snapshot);
  const retained = resourceMetadata.peek(key);
  if (retained) return resourceMetadata.acquire(key,{peak:1,load:() => retained});
  const url = '/api/deployment/operators' + (snapshot ? '?snapshot=' + encodeURIComponent(snapshot) : '');
  const art = await acquireResourceCatalog(snapshot).catch(error => {
    if (error.retryable) throw error;
    void reportDiagnostic('ui.asset_unavailable',error);
    return null;
  });
  try {
    return await resourceMetadata.acquire(key,{peak:jsonPeak(operatorLimit),async load() {
      const catalog = await requestJson(url,{bodyLimit:operatorLimit},'干员资料不可用');
      return art ? withOperatorPortraits(catalog,art.value.entries) : catalog;
    }});
  } finally {art?.release();}
}

export async function loadOperatorCatalog(snapshot = null) {
  const handle = await acquireOperatorCatalog(snapshot);
  try {return handle.value;} finally {handle.release();}
}

export function operatorUnitId(catalog, operator) {
  for (const raw of [operator.templateId,operator.tmplId,operator.characterId,operator.charId,operator.skinId]) {
    if (typeof raw !== 'string' || !raw) continue;
    const id = raw.split(/[@#]/,1)[0];
    if (Object.hasOwn(catalog?.units ?? {},raw)) return raw;
    if (Object.hasOwn(catalog?.units ?? {},id)) return id;
  }
  return null;
}

export function withOperatorPortraits(catalog, entries) {
  const available = new Set(entries
    .filter(entry => entry.category === 'operators' && entry.path === `images/operators/${entry.gameId}.png`)
    .map(entry => entry.gameId));
  const units = Object.fromEntries(Object.entries(catalog.units).map(([id,unit]) => {
    if (unit.portrait) return [id,unit];
    // Some forms ship only a promotion portrait. Keep the same form ID.
    const portrait = [id, `${id}_2`, `${id}_1+`].find(key => available.has(key));
    return [id,portrait ? {...unit,portrait} : unit];
  }));
  return {...catalog,units};
}

function element(document, tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

export function operatorCard(document, operator, catalog, {member, compact = false} = {}) {
  const characterId = operator.templateId || operator.characterId || operator.charId;
  const unit = catalog?.units?.[operatorUnitId(catalog,operator)];
  const name = unit?.name || operator.name || operator.charName || characterId || '未知干员';
  const row = element(document, 'li', 'rogue-operator-card');
  const stamp = [professions[unit?.profession], Number.isInteger(operator.phase) && `精${operator.phase}`,
    Number.isInteger(operator.level) && operator.level > 0 && `Lv.${operator.level}`].filter(Boolean);
  const info = element(document, 'div', 'rogue-operator-info');
  addPortrait(document, info, unit || {name}, catalog?.snapshotId);
  const copy = element(document, 'div', 'rogue-operator-copy');
  copy.append(element(document, 'strong', '', name));
  if (stamp.length) copy.append(element(document, 'small', '', stamp.join(' · ')));
  if (operator.recruitType === 4) copy.append(element(document, 'small', 'rogue-operator-temporary', '临时招募'));
  info.append(copy);
  row.append(info);

  const skills = element(document, 'div', 'rogue-operator-skills');
  if (unit?.skills?.length === 0 || (!unit && member?.skillCount === 0)) {
    const icon = element(document, 'span', 'rogue-operator-skill rogue-no-skill');
    icon.setAttribute('role', 'img');
    icon.setAttribute('aria-label', '无技能');
    icon.title = '无技能';
    skills.append(icon);
    row.append(skills);
    return row;
  }

  const selected = member ? member.skillIndex : operator.skillIndex ?? operator.defaultSkillIndex;
  const skillCount = member?.skillCount ?? unit?.skills?.length ?? 0;
  const indexes = Array.from({length:Math.min(skillCount, 8)}, (_, index) => index)
    .filter(index => compact ? index === selected :
      member || !unit?.skills?.[index] || (Number.isInteger(operator.phase) && operator.phase >= unit.skills[index][1]));
  if (compact && !indexes.length && Number.isInteger(selected) && selected >= 0) indexes.push(selected);
  for (const index of indexes) {
    const skill = catalog?.skills?.[unit?.skills?.[index]?.[0]];
    const slot = element(document, 'span', 'rogue-operator-skill');
    const label = skill?.name || `技能 ${index + 1}`;
    slot.setAttribute('role', 'img');
    slot.setAttribute('aria-label', index === selected ? `${label} · 已选` : label);
    slot.title = label;
    slot.classList.toggle('selected', index === selected);
    addSkillIcon(document,slot,catalog,skill,index + 1);
    if (index === selected) {
      const flow = element(document, 'span', 'color-flow color-flow-perimeter rogue-skill-flow');
      flow.setAttribute('aria-hidden','true');
      slot.append(flow);
    }
    skills.append(slot);
  }
  if (skills.childElementCount) row.append(skills);
  return row;
}

/** The middle column starts one card above the repeating three-column rows. */
export function formationSlot(index) {
  if (index === 0) return {col:2, row:1};
  const col = (index - 1) % 3 + 1;
  return {col, row:Math.floor((index - 1) / 3) + (col === 2 ? 2 : 1)};
}

export function createFormationWorkspace(formation, roster, visible = () => true) {
  const document = formation.ownerDocument;
  let snapshot, catalog, catalogLease, signature, catalogPending = false, attempted = false, paintPending = false;
  const values = () => {
    const operators = Array.isArray(snapshot?.operators) ? snapshot.operators : null;
    const members = Array.isArray(snapshot?.formation) ? snapshot.formation : null;
    const capacity = Number.isSafeInteger(snapshot?.formationCapacity) &&
      snapshot.formationCapacity >= 0 && snapshot.formationCapacity <= 64 ? snapshot.formationCapacity : null;
    return {operators,members,capacity};
  };

  function render() {
    if (!visible()) { paintPending = true; return; }
    paintPending = false;
    const {operators,members,capacity} = values();
    const byId = new Map(operators?.map(operator => [operator.id, operator]));
    const membership = new Map(members?.map(member => [member.id, member]));
    const occupied = members?.length;
    const count = occupied == null && capacity == null ? '' : `${occupied ?? '—'}/${capacity ?? '—'}`;
    formation.querySelector('[data-formation-summary]').textContent = count;
    roster.querySelector('[data-formation-summary]').textContent = operators ? `${operators.length} 人` : '';

    if (formation.open) {
      const content = formation.querySelector('[data-formation-content]');
      if (!members) content.replaceChildren(element(document, 'p', 'empty-state', '等待读取本局编队'));
      else {
        const grid = element(document, 'ol', 'rogue-formation-grid');
        grid.setAttribute('aria-label', '当前编队');
        const total = Math.max(members.length, capacity ?? 0);
        for (let index = 0; index < total; index++) {
          const member = members[index];
          const row = member ? operatorCard(document, byId.get(member.id) ?? {}, catalog, {member}) :
            element(document,'li','rogue-operator-card rogue-formation-empty');
          if (!member) row.setAttribute('aria-label','空编队槽位');
          const {col,row:line} = formationSlot(index);
          row.dataset.column = col;
          row.style.setProperty('--formation-column', col);
          row.style.setProperty('--formation-row', line);
          grid.append(row);
        }
        const note = element(document,'p','rogue-formation-capacity',`编队上限 ${count}`);
        content.replaceChildren(grid, note);
      }
    }
    if (roster.open) {
      const content = roster.querySelector('[data-formation-content]');
      const list = element(document, 'ul', 'rogue-operator-list');
      for (const operator of operators ?? []) {
        const member = membership.get(operator.id);
        const row = operatorCard(document, operator, catalog, {member,compact:true});
        if (members) row.append(element(document,'small','rogue-operator-membership',member ? '已编队' : '未编队'));
        list.append(row);
      }
      const message = operators == null ? '等待读取本局招募名单' : '本局暂无已招募干员';
      content.replaceChildren(list.childElementCount ? list : element(document,'p','empty-state',message));
    }
  }

  function refresh() {
    render();
    if (!visible()) return;
    if (catalog || attempted || catalogPending || !snapshot?.operators?.length || !(formation.open || roster.open)) return;
    attempted = catalogPending = true;
    void acquireOperatorCatalog().then(handle => {
      if (!visible()) {handle.release();attempted = false;return;}
      catalogLease = handle;
      catalog = handle.value;
      render();
    })
      .catch(error => reportDiagnostic('ui.asset_unavailable',error)).finally(() => {catalogPending = false;});
  }

  for (const section of [formation, roster]) section.addEventListener('toggle', () => {
    if (section.open) {attempted = false;refresh();}
  });
  return {suspend() {catalogLease?.release();catalogLease=catalog=null;attempted=false;paintPending=true;},
    refreshIfPending() { if (paintPending) refresh(); }, draw(next) {
    // Progress updates can publish the same formation in a new snapshot.
    const nextSignature = JSON.stringify([next?.runId, next?.operators, next?.formation, next?.formationCapacity]);
    if (nextSignature === signature && !paintPending) return;
    signature = nextSignature;
    if (next?.runId !== snapshot?.runId) attempted = false;
    snapshot = next;
    refresh();
  }};
}
