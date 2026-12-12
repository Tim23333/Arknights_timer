import {resourceUrl, withResourceCatalog} from '../../shared/resources/catalog.mjs';
import {reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {stageAssetRoot} from './stageMatch.mjs';
import {bindWorkbenchToggle} from '../../shared/components/workbenchToggles.mjs';
import {createSummonPanel} from './summonPanel.mjs';

const enemyIcon = id => `images/enemy_icons/${id}.webp`;
const trapIcon = id => `images/chara_icons/${id}.webp`;
const variantIcons = {
  normal: ['combat_icon','icon_battle_normal'],
  elite: ['emergency_icon','icon_battle_elite'],
};

export function timeLabel(seconds) {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
}

export function createSimulatorControls(panel, {getPlayback, changeScenario, seek}) {
  const doc = panel.ownerDocument;
  const find = name => panel.querySelector(`[data-simulator-${name}]`);
  const timelineToggle = panel.querySelector('[data-simulator-display="showSpawnTime"]');
  const iconCatalog = new Map();
  let iconPaths = new Set(), assetRoot = stageAssetRoot(), iconRequest;
  let currentView, timelineRows = [], activeRow, markerSource;
  let timelineWave, timelineAnchors = [];
  let shared = false, lockedVariant = false;
  const customOpened = new Set();
  const focusName = {mode:'演算模式', variant:'模拟作战变体', phase:'地图阶段',
    order:'随机组', count:'敌人数量', permutation:'敌人排列'};
  for (const [key,label] of Object.entries(focusName)) find(key).setAttribute('aria-label',label);
  const segments = [...panel.querySelectorAll('[data-simulator-segments]')].map(group => {
    const input = find(group.dataset.simulatorSegments);
    group.addEventListener('click',event => {
      const button = event.target.closest('button');
      if (!button || button.disabled || input.value === button.value) return;
      input.value = button.value;
      input.dispatchEvent(new doc.defaultView.Event('change',{bubbles:true}));
    });
    return {group,input};
  });
  const summonsPanel = createSummonPanel(find('summons'), (branch, phase) => changeScenario('setBranch',branch,phase));

  function create(tag, text) {
    const element = doc.createElement(tag);
    if (text) element.textContent = text;
    return element;
  }

  function syncSegments(group,input) {
    const options = [...input.options];
    const previous = [...group.children];
    if (previous.length !== options.length || previous.some((button,index) =>
      button.value !== options[index].value || button.textContent !== options[index].text)) {
      const focus = group.contains(doc.activeElement) ? doc.activeElement.value : null;
      group.replaceChildren(...options.map(option => {
        const button = create('button',option.text);
        button.type = 'button';
        button.className = 'button';
        button.value = option.value;
        return button;
      }));
      if (focus !== null) {
        const buttons = [...group.children];
        const replacement = buttons.find(button => button.value === focus) ?? buttons.find(button => button.value === input.value);
        replacement?.focus({preventScroll:true});
      }
    }
    for (const button of group.children) {
      if (input === find('variant')) {
        const [standard, black] = variantIcons[button.value];
        const relic = button.value === 'elite' && currentView.eliteRelic;
        const path = (relic && source(relic)) ||
          `/resources/images/simulator/${currentView.blackTheme ? black : standard}.webp`;
        let art = button.querySelector('img');
        if (!art) {
          art = create('img');
          art.alt = '';
          button.prepend(art);
        }
        if (art.getAttribute('src') !== path) art.src = path;
      }
      button.setAttribute('aria-pressed',String(button.value === input.value));
      button.disabled = input.disabled;
    }
  }

  function select(name, items, selected) {
    const control = find(name);
    control.replaceChildren(...items.map(([value,label]) => {
      const option = create('option',label);
      option.value = String(value);
      return option;
    }));
    if (selected != null) control.value = String(selected);
  }

  function source(id, url = '') {
    const path = url.replace(/^\//, '');
    if (path.startsWith('images/relics/')) return iconCatalog.get(path.split('/').at(-1).replace(/\.webp$/, '')) ??
      iconCatalog.get(id);
    return iconCatalog.get(id) ?? (iconPaths.has(path) ? assetRoot + path : null) ??
      [enemyIcon(id), trapIcon(id)].filter(key => iconPaths.has(key)).map(key => assetRoot + key)[0] ??
      (url.startsWith('/assets/') ? url : null);
  }

  function image(id, name, url) {
    const src = source(id, url);
    if (!src) return null;
    const img = create('img');
    img.src = src;
    img.alt = name || '';
    img.title = name || '';
    img.loading = 'lazy';
    return img;
  }

  function choice(name, callback, options, disabled = () => false) {
    const group = find(name);
    const focused = group.contains(doc.activeElement) ? doc.activeElement.value : null;
    group.replaceChildren(...options.map(({name:label, key, pressed, src, iconId}) => {
      const button = create('button');
      button.type = 'button';
      button.disabled = disabled(key);
      button.value = key;
      button.className = 'button';
      button.dataset[`simulator${name === 'bonus' ? 'BonusKey' : 'Option'}`] = key;
      button.setAttribute('aria-pressed', String(pressed));
      const art = image(iconId ?? key, '', src);
      if (art) button.append(art);
      button.append(label || '无额外敌人');
      button.addEventListener('click', () => callback(key));
      if (focused === key) queueMicrotask(() => button.focus({preventScroll:true}));
      return button;
    }));
  }

  function customGroups(view) {
    const body = find('custom');
    const focused = doc.activeElement?.dataset.simulatorCustomChoice;
    body.hidden = view.order !== 'custom';
    if (body.hidden) return;
    body.replaceChildren(...view.customWaves.map(wave => {
      const details = create('details');
      details.open = customOpened.has(wave.index) || (customOpened.size === 0 && wave.index === view.customWaves[0].index);
      details.className = 'stage-simulator-random-wave';
      details.append(create('summary', `第 ${wave.index + 1} 波`));
      details.addEventListener('toggle', () => {
        if (!details.isConnected) return;
        if (details.open) customOpened.add(wave.index);
        else customOpened.delete(wave.index);
      });
      for (const fragment of wave.fragments) {
        const section = create('div');
        section.append(create('strong', `片段 ${fragment.part + 1}`));
        for (const group of fragment.groups) {
          const row = create('div');
          row.className = 'stage-simulator-random-group';
          row.setAttribute('role','group');
          row.setAttribute('aria-label', `片段 ${fragment.part + 1} 随机组 ${group.group}`);
          const label = create('div', group.group);
          const cards = create('div');
          cards.className = 'stage-simulator-choices';
          row.append(label,cards);
          for (const [offset, option] of [null, ...group.choices].entries()) {
            const index = offset - 1;
            const button = create('button');
            button.type = 'button';
            button.className = 'button stage-simulator-random-card';
            button.dataset.simulatorCustomChoice = JSON.stringify([fragment.key,group.group,index]);
            button.setAttribute('aria-pressed', String(group.selected === index));
            for (const action of option?.actions ?? []) {
              const item = create('span', action.type === 'EMPTY' ? '空位' :
                `${action.name}${action.count > 1 ? ` ×${action.count}` : ''}`);
              const art = action.type !== 'EMPTY' && image(action.key, '');
              if (art) item.prepend(art);
              button.append(item);
            }
            if (!button.childElementCount) button.append(option ? '空位' : '随机');
            if (Number.isFinite(option?.chance)) button.append(create('small', `${option.chance}%`));
            button.addEventListener('click', () => {
              if (index !== group.selected) changeScenario('selectCustom', fragment.key, group.group, index);
            });
            cards.append(button);
            if (focused === button.dataset.simulatorCustomChoice) queueMicrotask(() => button.focus({preventScroll:true}));
          }
          section.append(row);
        }
        details.append(section);
      }
      return details;
    }));
    if (!view.customWaves.length) body.append(create('small', '此关卡当前没有可选随机组'));
  }

  function drawTimeline(view) {
    const body = find('timeline');
    const waves = Array.isArray(view.timeline) ? view.timeline : view.timeline?.waves;
    timelineRows = [];
    timelineAnchors = [];
    timelineWave = undefined;
    activeRow = null;
    const heading = view.mode === 'wave_summons' && view.branch
      ? create('h4', view.branchPhase < 0 ? view.branchName : `${view.branchName} #${view.branchPhase + 1}`) : null;
    const sections = (waves ?? []).map((wave, index) => {
      const section = create('section');
      if (view.mode === 'wave_normal') {
        const heading = create('h4', `第 ${index + 1} 波`);
        section.append(heading);
        if (index > 0 && wave.timeline.length) timelineAnchors.push(heading);
      }
      const rows = [];
      timelineRows.push(rows);
      if (wave.preDelay > 0) section.append(create('small', `等待 ${wave.preDelay} 秒`));
      const list = create('ul');
      for (const entry of wave.timeline) {
        const entries = new Map();
        for (const action of entry.actions) {
          if (!action.key || !['SPAWN','ACTIVATE_PREDEFINED'].includes(action.actionType)) continue;
          const entity = view.entity(action.key);
          if (entries.has(entity.key)) entries.get(entity.key).count++;
          else entries.set(entity.key, {...entity, count:1});
        }
        if (!entries.size) continue;
        const row = create('li');
        row.append(create('span', timeLabel(entry.t)));
        for (const entity of entries.values()) {
          const art = image(entity.key, entity.name);
          row.append(art ?? create('small',entity.name), ...(entity.count > 1 ? [create('small',`×${entity.count}`)] : []));
        }
        list.append(row);
        rows.push({time:entry.t,row});
        timelineAnchors.push(row);
      }
      section.append(list);
      if (view.mode === 'wave_normal' && wave.timeline.length) {
        const end = create('small', wave.maxTimeWaitingForNextWave >= 0
          ? `清敌或等待至多 ${wave.maxTimeWaitingForNextWave} 秒` : '等待清敌');
        section.append(end);
        timelineAnchors.push(end);
      }
      if (wave.postDelay > 0) section.append(create('small', `、等待 ${wave.postDelay} 秒`));
      return section;
    });
    body.replaceChildren(...(heading ? [heading,...sections] : sections));
    body.hidden = !timelineToggle.checked || !body.childElementCount;
  }

  function render(view, sharedConditions = false, lockVariant = false) {
    find('options').hidden = !view;
    find('camera').hidden = !view;
    summonsPanel.render(view);
    if (!view) {
      find('timeline').hidden = true;
      find('markers').replaceChildren();
      currentView = markerSource = null;
      return;
    }
    currentView = view;
    shared = sharedConditions;
    lockedVariant = lockVariant;
    const summons = view.mode === 'wave_summons';
    find('mode-field').hidden = !view.branches.length;
    find('mode').value = view.mode;
    find('normal').hidden = summons;
    find('variant-field').hidden = summons || !view.canElite;
    find('variant').disabled = !view.canElite || sharedConditions || lockVariant;
    find('variant').value = view.eliteMode ? 'elite' : 'normal';
    find('phase-field').hidden = !view.phases.length;
    select('phase', view.phases.map((_, index) => [index,`阶段 ${index + 1}`]), view.phase);
    find('order').value = view.order;
    const predefined = view.order === 'predefined' && view.predefined;
    select('count', view.counts.map(count => [count,String(count)]), view.chosenCount);
    select('permutation',view.permutations.map((value,index) => [value,String(index + 1)]),view.chosen);
    find('count-field').hidden = !predefined || !view.counts.length;
    for (const key of ['permutation-field','trap-order']) find(key).hidden = !predefined || !view.permutations.length;
    find('choices-field').hidden = !view.choices.length;
    find('bonus-field').hidden = !view.bonusChoices.length;
    find('random-note').hidden = view.order !== 'predefined' || predefined;
    choice('choices', value => changeScenario('toggleOption',value), view.choices,
      key => sharedConditions && ['shadvr','shadvr2','copper_r','calamity','extra'].includes(key));
    choice('bonus', value => changeScenario('selectBonus',value), view.bonusChoices.map(entity => ({
      ...entity, pressed:entity.key === view.bonus,
    })));
    const bonusLabel = find('bonus-field').firstElementChild;
    const badge = view.bonusChoices.length && image('', '', 'images/is/DLDGPN.webp');
    bonusLabel.replaceChildren(...(badge ? [badge,'奖励敌人'] : ['奖励敌人']));
    for (const {group,input} of segments) syncSegments(group,input);
    customGroups(view);
    drawTimeline(view);
  }

  function drawProgress(playback) {
    if (!playback) return;
    const markers = playback.markers;
    const duration = playback.duration;
    if (markerSource !== markers && (markers.length || find('markers').childElementCount)) {
      markerSource = markers;
      const times = new Set();
      find('markers').replaceChildren(...markers.flatMap(({t,key}) => {
        const time = Math.floor(t);
        if (!duration || time > duration || times.has(time)) return [];
        times.add(time);
        const button = create('button');
        const entity = playback.view.entity(key);
        const name = `${timeLabel(time)} ${entity.name}`;
        button.type = 'button';
        button.title = name;
        button.setAttribute('aria-label',name);
        button.style.left = `${time / duration * 100}%`;
        const art = image(entity.key, '');
        if (art) button.append(art);
        button.addEventListener('click', () => seek(time));
        return [button];
      }));
    }
    if (find('phase').value !== String(playback.phase)) find('phase').value = String(playback.phase);
    const container = find('timeline');
    if (!timelineRows.length || container.hidden) return;
    const wave = playback.view.mode === 'wave_summons' ? 0 : playback.wave;
    const waveChanged = timelineWave !== wave;
    timelineWave = wave;
    const rows = timelineRows[wave] ?? [];
    const anchor = waveChanged && playback.view.mode === 'wave_normal' && playback.view.isolatedTimeline
      ? timelineAnchors[playback.view.timelineOffset(wave)] : null;
    if (anchor) container.scrollTop = anchor.offsetTop;
    let item;
    for (const entry of rows) {
      if (entry.time > playback.waveTime) break;
      item = entry;
    }
    item ??= rows[0];
    if (item === activeRow) return;
    activeRow?.row.removeAttribute('aria-current');
    activeRow = item;
    if (!item) return;
    item.row.setAttribute('aria-current','true');
    if (anchor) return;
    if (item.row.offsetTop < container.scrollTop || item.row.offsetTop + item.row.offsetHeight > container.scrollTop + container.clientHeight) {
      container.scrollTop = item.row.offsetTop - container.clientHeight / 3;
    }
  }

  const bindings = {mode:'setMode', variant:'setVariant', phase:'setPhase', order:'setOrder',
    count:'setCount', permutation:'setPermutation'};
  for (const [name,method] of Object.entries(bindings)) {
    find(name).addEventListener('change', event => changeScenario(method,
      ['phase','count'].includes(name) ? Number(event.target.value) : event.target.value));
  }
  find('fit').addEventListener('click', () => getPlayback()?.fit());
  find('zoom').addEventListener('input', event => {
    const magnitude = Number(event.target.value);
    find('zoom-value').value = `${magnitude.toFixed(2)}×`;
    getPlayback()?.zoom(magnitude);
  });
  const displays = [...panel.querySelectorAll('[data-simulator-display]')];
  const displayPreferences = {showAllRange:'simulatorShowRange', showAllTimers:'simulatorShowTimers',
    showMovementSpeedBuffIcon:'simulatorShowSpeedIcon', showSpawnTime:'simulatorShowTimeline'};
  for (const input of displays) {
    const key = input.dataset.simulatorDisplay;
    const save = displayPreferences[key] && bindWorkbenchToggle(input,displayPreferences[key]);
    input.addEventListener('change', () => {
      if (key === 'showSpawnTime') find('timeline').hidden = !input.checked || !find('timeline').childElementCount;
      else getPlayback()?.setDisplay(key,input.checked);
      if (save) void save();
    });
  }

  return {render, drawProgress, setAssets(paths, snapshotId) {
    assetRoot = stageAssetRoot(snapshotId);
    iconCatalog.clear();
    iconPaths = new Set(Array.isArray(paths) ? paths : []);
    for (const img of panel.querySelectorAll('[data-simulator-icon]')) {
      const path = `images/is/${img.dataset.simulatorIcon}.webp`;
      if (iconPaths.has(path)) img.src = assetRoot + path;
      else img.removeAttribute('src');
    }
    customOpened.clear();
    const token = iconRequest = Symbol();
    void withResourceCatalog(snapshotId,({entries}) => {
      if (iconRequest !== token) return;
      for (const entry of entries) {
        if (!['enemies','roguelike','operators'].includes(entry.category)) continue;
        for (const id of [entry.gameId, ...(entry.gameIds ?? [])].filter(Boolean)) iconCatalog.set(id, resourceUrl(entry,snapshotId));
        iconCatalog.set(entry.path.split('/').at(-1).replace(/\.[^.]+$/,''),resourceUrl(entry,snapshotId));
      }
      if (currentView) render(currentView,shared,lockedVariant);
    }).catch(error => reportDiagnostic('ui.asset_unavailable',error));
  }, applyDisplay(playback) {
    for (const input of displays) playback.setDisplay(input.dataset.simulatorDisplay,input.checked);
    playback.zoom(Number(find('zoom').value));
  }};
}
