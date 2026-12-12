import {createRoundMeteors} from './roundMeteors.mjs';
import {createContributionWave} from './contributionWave.mjs';
import {createPager} from '../../../shared/components/pagination.mjs';
import {bindGoldFoil} from '../../../shared/components/goldFoil.mjs';
import {createTableRenderer} from '../../../shared/components/tableRenderer.mjs';
import {roundLabel} from './fields.mjs';
import {display} from './report.mjs';

export function element(doc, tag, text) {
  const node = doc.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

export function choices(select, options, fallback) {
  const signature = JSON.stringify(options);
  if (select.dataset.valueSignature !== signature) {
    const current = options.some(([key]) => String(key) === select.value) ? select.value : fallback;
    select.replaceChildren(...options.map(([key, label]) => {
      const option = element(select.ownerDocument, 'option', label);
      option.value = key;
      return option;
    }));
    if (current !== undefined) select.value = String(current);
    select.dataset.valueSignature = signature;
  }
  return select.value;
}

function addHeat(renderer, rows) {
  for (const source of rows) {
    const row = renderer.rowFor(source.id);
    if (!row) continue;
    row.classList.toggle('beta-total', source.id === 'total');
    row.classList.toggle('beta-alert', source.phase?.includes('全员漏怪') ?? false);
    for (const td of row.cells) {
      const key = td.dataset.columnKey;
      if (!/^(leaks|assist|hp|power|seat)\d$/.test(key)) continue;
      const value = source[key];
      const number = Number(value);
      const level = Number.isFinite(number) && number > 0 ? String(Math.min(4, 1 + Math.floor(Math.log2(number + 1)))) : '';
      if (td.dataset.level !== level) td.dataset.level = level;
    }
  }
}

export function reportTable(host, columns, name, {heat = false, rowOpen, cellValue, renderContent, renderHeader, renderRow, className = '', paginated = true, emptyMessage = '暂无可展示记录。'} = {}) {
  const doc = host.ownerDocument;
  const table = element(doc, 'table');
  table.id = host.id.replace('-host','');
  table.className = ['data-table', heat ? 'beta-grid' : '', className].filter(Boolean).join(' ');
  table.setAttribute('aria-label', name);
  table.append(element(doc,'thead'), element(doc,'tbody'));
  host.append(table);
  const renderer = createTableRenderer(table, {showFit:true, renderContent, renderHeader, renderRow, emptyMessage});
  let current = [];
  let currentColumns = columns;
  const draw = () => {
    const page = pager ? pager.slice(current) : {items:current, offset:0};
    const values = cellValue ?? ((row, column) => display(row[column.key]));
    const changed = renderer.update(currentColumns, page.items, values, page.offset);
    if (!changed) return;
    if (heat) addHeat(renderer, page.items);
    if (rowOpen) {
      for (const row of page.items) {
        const tr = renderer.rowFor(row.id);
        if (tr) tr.ondblclick = () => rowOpen(row);
      }
    }
  };
  const pager = paginated ? createPager(name, draw, 10) : null;
  if (pager) host.before(pager.element);
  return (rows, nextColumns = columns) => {
    current = rows;
    currentColumns = nextColumns;
    if (pager) pager.element.hidden = rows.length === 0;
    draw();
  };
}

function setHopTiming(glyphs, allowPairs = true) {
  const shuffled = [...glyphs];
  for (let i = shuffled.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
  }
  let delay = Math.random() * 450;
  for (let i = 0; i < shuffled.length;) {
    const size = allowPairs && shuffled.length > 2 && Math.random() < 0.5 ? 2 : 1;
    const period = 1900 + Math.random() * 1100;
    const lift = -(2 + Math.random() * 2);
    for (const glyph of shuffled.slice(i, i + size)) {
      glyph.style.setProperty('--hop-delay', `${delay}ms`);
      glyph.style.setProperty('--hop-period', `${period}ms`);
      glyph.style.setProperty('--hop-lift', `${lift}px`);
    }
    i += size;
    delay += 180 + Math.random() * 250;
  }
}

function renderBossDamage(amount, value) {
  if (amount.textContent === value) return;
  const doc = amount.ownerDocument;
  // Keep the timing of existing places when only their value changes.
  if (amount.children.length && amount.textContent.replace(/\d/g, '#') === value.replace(/\d/g, '#')) {
    Array.from(amount.childNodes).forEach((node, i) => {
      if (node.textContent !== value[i]) node.firstChild.textContent = value[i];
    });
    return;
  }
  const digits = [];
  const nodes = Array.from(value, character => {
    if (!/\d/.test(character)) return doc.createTextNode(character);
    const digit = element(doc, 'span');
    digit.className = 'beta-damage-digit';
    const ink = element(doc, 'span', character);
    ink.className = 'beta-rainbow-ink';
    ink.style.setProperty('--ink-offset', String(digits.length));
    digit.append(ink);
    digits.push(digit);
    return digit;
  });
  setHopTiming(digits);
  // Each amount flows independently of its digits' hop and the contribution meter.
  if (!amount.style.getPropertyValue('--ink-period')) {
    const period = 3 + Math.random() * 4;
    amount.style.setProperty('--ink-period', `${period}s`);
    amount.style.setProperty('--ink-delay', `${-period * Math.random()}s`);
    amount.style.setProperty('--ink-angle', `${65 + Math.random() * 50}deg`);
    amount.style.setProperty('--ink-direction', Math.random() < .5 ? 'normal' : 'reverse');
  }
  amount.replaceChildren(...nodes);
}

function createContributionFill(doc) {
  const fill = element(doc, 'span');
  const liquid = element(doc, 'span');
  liquid.className = 'beta-contribution-liquid color-flow';
  const wave = createContributionWave();
  const period = wave.height / 8;
  fill.style.setProperty('--wave-height', `${wave.height}px`);
  fill.style.setProperty('--wave-envelope', `${wave.width}px`);
  fill.style.setProperty('--wave-outset-ratio', String(wave.outset / wave.width));
  liquid.style.setProperty('--wave-cutout', wave.mask);
  liquid.style.animationDuration = `${period}s`;
  liquid.style.animationDelay = `${-Math.random() * period}s`;
  const colorPeriod = 4 + Math.random() * 3;
  liquid.style.setProperty('--bar-color-period', `${colorPeriod}s`);
  liquid.style.setProperty('--bar-color-delay', `${-Math.random() * colorPeriod}s`);
  liquid.style.setProperty('--bar-color-direction', Math.random() < .5 ? 'normal' : 'reverse');
  fill.append(liquid);
  return fill;
}

function updateContribution(track, percent) {
  track.hidden = percent == null;
  if (track.hidden) {
    track.removeAttribute('aria-valuenow');
    track.style.removeProperty('--share');
    return;
  }
  const next = Math.max(0, Math.min(100, percent));
  const previous = track.getAttribute('aria-valuenow');
  if (previous === String(next)) return;
  track.toggleAttribute('data-growing', next > Number(previous));
  track.setAttribute('aria-valuenow', String(next));
  track.style.setProperty('--share', String(next / 100));
}

function drawRoundCell(cell, content) {
  const doc = cell.ownerDocument;
  if (content.hiddenBossEntry) return; // The merged cell is rendered once the visible column order is known.
  if (content.status) {
    if (cell.firstElementChild?.textContent !== content.status || !cell.firstElementChild.matches('strong')) {
      const status = element(doc, 'strong', content.status);
      status.className = content.status === '已阵亡' ? 'beta-round-eliminated' : 'beta-round-disconnected';
      cell.replaceChildren(status);
    }
    return;
  }
  if (content.bossSeat) {
    let button = cell.firstElementChild;
    if (!button?.matches('.beta-boss-seat')) {
      button = element(doc,'button'); button.type = 'button'; button.className = 'beta-boss-seat';
      const damage = element(doc,'strong');
      const track = element(doc,'span');
      track.className = 'beta-contribution-track';
      track.setAttribute('role','meter');
      track.setAttribute('aria-label','伤害贡献');
      track.setAttribute('aria-valuemin','0');
      track.setAttribute('aria-valuemax','100');
      track.append(createContributionFill(doc));
      button.append(element(doc,'small','结算伤害'),damage,element(doc,'span'),track);
      cell.replaceChildren(button);
    }
    button.dataset.bossSeat = content.bossSeat;
    button.dataset.round = content.round;
    button.setAttribute('aria-label',content.label);
    renderBossDamage(button.children[1], content.damage);
    button.children[2].textContent = content.contribution;
    updateContribution(button.children[3], content.percent);
    return;
  }
  if (content.items) {
    let list = cell.firstElementChild;
    if (!list?.matches('.beta-round-metrics')) {
      list = element(doc, 'dl');
      list.className = 'beta-round-metrics';
      for (const {key, label} of content.items) {
        const value = element(doc, 'dd');
        value.dataset.metric = key;
        list.append(element(doc, 'dt', label), value);
      }
      cell.replaceChildren(list);
    }
    content.items.forEach(({value, result}, index) => {
      const line = list.children[index * 2 + 1];
      if (line.textContent !== value) line.textContent = value;
      line.toggleAttribute('data-unknown', value === '—');
      if (result) line.dataset.result = result;
      else line.removeAttribute('data-result');
    });
    if (content.stateLabel) {
      const badge = list.nextElementSibling ?? element(doc, 'span');
      if (badge.textContent !== content.stateLabel) badge.textContent = content.stateLabel;
      badge.className = content.stateLabel === '已阵亡' ? 'beta-round-eliminated' : 'beta-round-disconnected';
      if (!badge.parentElement) cell.append(badge);
    } else {
      list.nextElementSibling?.remove();
    }
    return;
  }
  if (!cell.firstElementChild) {
    const title = element(doc, 'strong');
    if (!content.total) {
      const button = element(doc, 'button');
      button.type = 'button';
      button.className = 'beta-round-disclosure ledger-disclosure';
      button.dataset.round = content.round;
      button.append(element(doc, 'span'));
      title.append(button);
    }
    cell.append(title, element(doc, 'span'));
  }
  const title = cell.querySelector('.beta-round-disclosure > span') ?? cell.firstElementChild;
  if (title.textContent !== content.label) title.textContent = content.label;
  if (cell.lastElementChild.textContent !== content.phase) cell.lastElementChild.textContent = content.phase;
  cell.parentElement.classList.toggle('beta-total', content.total);
  cell.parentElement.classList.toggle('beta-alert', content.phase.includes('全员漏怪'));
  cell.parentElement.classList.toggle('beta-current-round', content.current);
  if (content.current) cell.setAttribute('aria-current', 'step');
  else cell.removeAttribute('aria-current');
}

function updateSelfBadge(cell, self) {
  const existing = cell.querySelector('.beta-player-heading');
  if (Boolean(existing) === self) return;
  const label = cell.querySelector('.column-drag-label');
  if (!self) {
    existing.replaceWith(label);
    return;
  }
  const heading = element(cell.ownerDocument, 'div');
  heading.className = 'beta-player-heading';
  const mark = element(cell.ownerDocument, 'span');
  mark.className = 'beta-self-badge';
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', '本机玩家');
  const ink = element(cell.ownerDocument, 'span', 'YOU');
  ink.setAttribute('aria-hidden', 'true');
  bindGoldFoil(ink, 'beta-self-pulse');
  mark.append(ink);
  label.before(heading);
  heading.append(label, mark);
}

function drawPlayerHeader(cell, {player, self}) {
  if (!player) return;
  const signature = JSON.stringify([self, player.strategy, player.details, player.status, player.observed, player.bandId, player.image]);
  if (cell.dataset.playerSignature === signature) return;
  cell.dataset.playerSignature = signature;
  cell.toggleAttribute('data-observed', player.observed);
  updateSelfBadge(cell, self);
  const doc = cell.ownerDocument;
  let mask = cell.querySelector('.beta-player-inactive-mask');
  if (player.status) {
    if (!mask) {
      mask = element(doc, 'strong');
      mask.className = 'beta-player-inactive-mask';
      cell.append(mask);
    }
    mask.toggleAttribute('data-disconnected', player.status !== '已阵亡');
    if (mask.textContent !== player.status) mask.textContent = player.status;
  } else {
    mask?.remove();
  }
  let content = cell.querySelector('.beta-round-player');
  if (!player.strategy && !player.details?.length && !player.image) {
    content?.remove();
    return;
  }
  if (!content) {
    content = element(doc, 'div');
    content.className = 'beta-round-player';
    content.append(element(doc, 'div'));
    cell.append(content);
  }
  let image = content.querySelector('img');
  if (player.image) {
    if (!image) {
      image = element(doc, 'img');
      image.alt = '';
      image.width = image.height = 51;
      content.prepend(image);
    }
    if (image.getAttribute('src') !== player.image) image.src = player.image;
    image.dataset.bandId = player.bandId;
  } else image?.remove();
  const description = content.lastElementChild;
  let strategy = description.querySelector('strong');
  if (player.strategy) {
    if (!strategy) {
      strategy = element(doc, 'strong');
      description.prepend(strategy);
    }
    if (strategy.textContent !== player.strategy) {
      strategy.textContent = player.strategy;
      strategy.title = '策略干员 · ' + player.strategy;
    }
  } else strategy?.remove();
  let status = description.querySelector('dl');
  if (player.details?.length) {
    if (!status) {
      status = element(doc, 'dl');
      status.className = 'beta-player-status';
      description.append(status);
    }
    if (status.childElementCount !== player.details.length * 2) {
      status.replaceChildren(...player.details.flatMap(() => [element(doc, 'dt'), element(doc, 'dd')]));
    }
    player.details.forEach(([label, value], index) => {
      const term = status.children[index * 2], data = term.nextElementSibling;
      if (term.textContent !== label) term.textContent = label;
      if (data.textContent !== value) data.textContent = value;
    });
  } else status?.remove();
}

const hiddenBossLabel = '进入隐秘BOSS回合';

function arrangeRoundCells(tr, row, columns) {
  if (!row.boss && !tr.hasAttribute('data-merged-seats')) return;
  const cells = Array.from(tr.cells);
  const disclosure = tr.querySelector('.beta-round-disclosure');
  if (disclosure) disclosure.disabled = !!row.skipped;
  const participants = cells.filter(cell => {
    const key = cell.dataset.columnKey;
    return key.startsWith('seat') && (row.skipped || (row.hiddenBossEntry && !row[key]?.stateLabel));
  });
  const anchor = participants[0];
  tr.toggleAttribute('data-merged-seats', !!anchor);
  const separated = anchor && cells.indexOf(participants.at(-1)) - cells.indexOf(anchor) + 1 !== participants.length;
  const table = tr.closest('table');
  const headers = new Map(Array.from(table.tHead.rows[0].cells, th => {
    th.id ||= table.id + '-header-' + th.dataset.columnKey;
    return [th.dataset.columnKey, th.id];
  }));
  for (const cell of cells) {
    const participant = participants.includes(cell);
    const hidden = participant && cell !== anchor;
    const span = cell === anchor ? participants.length : 1;
    if (cell.hidden !== hidden) cell.hidden = hidden;
    if (cell.colSpan !== span) cell.colSpan = span;
    const key = cell.dataset.columnKey;
    const name = columns.find(column => column.key === key)?.label;
    const headerIds = cell === anchor ? participants.map(td => headers.get(td.dataset.columnKey)).join(' ') : headers.get(key);
    if (cell.headers !== headerIds) cell.headers = headerIds;
    // If seats are interleaved (including manually reordered columns), label the remaining status cards explicitly.
    if (separated && !participant && key.startsWith('seat')) cell.dataset.statusSeat = name;
    else delete cell.dataset.statusSeat;
    if (!participant || !row.hiddenBossEntry) continue;
    if (cell.hidden) {
      if (cell.firstChild) cell.replaceChildren();
    } else {
      let banner = cell.querySelector('.beta-hidden-boss-entry');
      if (!banner) {
        banner = element(tr.ownerDocument, 'strong');
        banner.className = 'beta-hidden-boss-entry';
        const ink = element(tr.ownerDocument, 'span');
        ink.className = 'beta-rainbow-ink';
        const glyphs = Array.from(hiddenBossLabel, character => element(tr.ownerDocument, 'span', character));
        setHopTiming(glyphs, false);
        ink.append(...glyphs);
        banner.append(ink);
        cell.replaceChildren(banner);
      }
      cell.title = participants.map(td => columns.find(c => c.key === td.dataset.columnKey).label).join('、') + ' · ' + hiddenBossLabel;
      if (separated) banner.dataset.seats = participants.map(td => columns.find(c => c.key === td.dataset.columnKey).label).join('、');
      else delete banner.dataset.seats;
    }
  }
}

export function roundMatrixTable(host) {
  let currentRound = null;
  let framedRow = null;
  const draw = reportTable(host, [], '回合统计', {
    paginated:false, className:'beta-round-matrix', renderContent:drawRoundCell, renderHeader:drawPlayerHeader, renderRow:arrangeRoundCells,
    cellValue(row, {key, player}) {
      if (key === 'round') {
        const label = row.boss ? `第 ${row.round} 回合` : row.id === 'total' ? row.round : roundLabel(row.round);
        const current = row.round === currentRound;
        const phase = row.boss ? [row.round===15?'隐匿 Boss':'Boss',row.phase==='—'?'':row.phase].filter(Boolean).join(' · ') : row.phase;
        return {text:label, title:`${label} · ${row.phase}`, content:{label, round:row.round, phase, current, total:row.id === 'total'}};
      }
      const content = row[key];
      const projected = Number.isInteger(currentRound) && Number.isInteger(row.round) && row.round >= currentRound;
      const status = content.stateLabel || (projected ? player?.status : '');
      if (row.skipped) return {text:'本局未触发',content:{status:'本局未触发'}};
      if (row.hiddenBossEntry) {
        return content.stateLabel ? {text:content.stateLabel,content:{status:content.stateLabel}}
          : {text:hiddenBossLabel,content:{hiddenBossEntry:true}};
      }
      if (row.boss && (content.damage != null || content.percent != null || !status)) {
        const damage = content.damage?.toLocaleString('en-US') ?? '—';
        const contribution = '贡献 ' + (content.percent == null ? '—' : content.percent+'%');
        const label = [row.round+' 回合',player?.label ?? ('第 '+key.slice(4)+' 席'),damage,contribution].filter(Boolean).join(' · ');
        return {text:label,content:{bossSeat:key.slice(4),round:row.round,damage,percent:content.percent,
          contribution,label}};
      }
      if (status && content.items.every(item => item.value === '—')) {
        return {text:status, content:{status}};
      }
      const text = content.items.map(({label,value}) => `${label} ${value === '—' ? '不可用' : value}`).join(' · ');
      return {text, title:status ? `${status} · ${text}` : text, content:status ? {...content, stateLabel:status} : content};
    },
  });
  const frame = element(host.ownerDocument, 'div');
  frame.className = 'beta-round-frame';
  frame.hidden = true;
  frame.setAttribute('aria-hidden', 'true');
  host.append(frame);
  const syncMotion = createRoundMeteors(frame);

  const positionFrame = () => {
    const bounds = framedRow?.getBoundingClientRect();
    frame.hidden = !bounds?.width || !bounds.height;
    const zoom = host.currentCSSZoom || 1;
    if (!frame.hidden) {
      const viewport = host.getBoundingClientRect();
      Object.assign(frame.style, {
        left: `${(bounds.left - viewport.left) / zoom - host.clientLeft + host.scrollLeft}px`,
        top: `${(bounds.top - viewport.top) / zoom - host.clientTop + host.scrollTop}px`,
        width: `${bounds.width / zoom}px`,
        height: `${bounds.height / zoom}px`,
      });
    }
    syncMotion(bounds?.width / zoom, bounds?.height / zoom);
  };
  let resize;
  const observeFrame = () => {
    resize?.disconnect();
    resize = undefined;
    positionFrame();
    const table = framedRow?.closest('table');
    if (!table) return;
    const observer = new host.ownerDocument.defaultView.ResizeObserver(() => {
      if (observer === resize) positionFrame();
    });
    resize = observer;
    resize.observe(framedRow);
    resize.observe(table);
  };
  host.closest('details.index-note')?.addEventListener('breeze-note-document-changed', observeFrame);
  return (rows, columns, round, reviewRound = null) => {
    currentRound = round;
    draw(rows, columns);
    const row = reviewRound == null ? host.querySelector('.beta-current-round')
      : host.querySelector(`.beta-round-disclosure[data-round="${reviewRound}"]:enabled`)?.closest('tr');
    if (row === framedRow) return;
    framedRow = row;
    observeFrame();
  };
}

export function miniature(host, content) {
  const doc = host.ownerDocument;
  const table = element(doc,'table'), head = element(doc,'thead'), body = element(doc,'tbody');
  const header = element(doc,'tr');
  header.append(...content.columns.map(value => element(doc,'th',value)));
  head.append(header);
  for (const columns of content.data) {
    const row = element(doc,'tr');
    row.append(...columns.map(value => element(doc,'td',display(value))));
    body.append(row);
  }
  table.append(head,body);
  host.replaceChildren(table);
}
