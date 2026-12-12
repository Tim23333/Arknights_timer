export function createSummonPanel(panel, summon) {
  const doc = panel.ownerDocument;
  const body = panel.querySelector('[data-simulator-summon-groups]');
  const choices = new Map();
  let rendered;
  let active;

  function element(tag, text) {
    const node = doc.createElement(tag);
    if (text) node.textContent = text;
    return node;
  }

  const missingPlacement = '关卡未配置该装置的位置';
  function description(line) {
    const paragraph = element('p');
    let end = 0;
    // Tomimi's inline markers are data. Build nodes so unknown markup stays text.
    for (const match of line.matchAll(/\$([^$]+)\$|<(@[\w.-]+|\$[\w.-]+)>([^<>]+)<\/>/gu)) {
      paragraph.append(line.slice(end,match.index),element('strong',match[1] ?? match[3]));
      end = match.index + match[0].length;
    }
    paragraph.append(line.slice(end));
    return paragraph;
  }
  function choice(branch, phase, text, info = branch) {
    const button = element('button',text);
    button.type = 'button';
    button.className = 'button';
    button.dataset.simulatorSummonBranch = branch.key;
    button.dataset.simulatorSummonPhase = String(phase);
    button.setAttribute('aria-pressed','false');
    if (phase >= 0) {
      const label = `${branch.name} 第 ${phase + 1} 阶段`;
      button.setAttribute('aria-label',label);
      if (Number.isFinite(info.delay) && info.delay > 0) button.title = `${label} · 等待 ${info.delay} 秒`;
    } else if (branch.tooltip) button.title = branch.tooltip;
    if (info.unavailable) {
      button.disabled = true;
      button.title = missingPlacement;
    }
    button.addEventListener('click',() => summon(branch.key,phase));
    return button;
  }

  function populate(branches) {
    choices.clear();
    active = null;
    const groups = new Map();
    for (const branch of branches) {
      if (!groups.has(branch.group)) groups.set(branch.group,[]);
      groups.get(branch.group).push(branch);
    }
    body.replaceChildren(...Array.from(groups,([group,entries]) => {
      const section = element('section');
      if (groups.size > 1) section.append(element('h5',`第 ${group + 1} 形态`));
      for (const branch of entries) {
        if (!branch.phases.length) {
          const button = choice(branch,-1,branch.name);
          choices.set(branch.key,{row:button,buttons:new Map([[-1,button]])});
          section.append(button);
          if (branch.unavailable) section.append(element('small',missingPlacement));
          continue;
        }
        const details = element('details');
        details.dataset.simulatorSummonGroup = branch.key;
        const summary = element('summary',branch.name);
        const phases = element('div');
        phases.className = 'stage-simulator-summon-phases';
        const buttons = new Map(branch.phases.map((phase,index) =>
          [index,choice(branch,index,String(index + 1),phase)]));
        phases.append(...buttons.values());
        details.append(summary,phases);
        if (branch.tooltip) details.append(...branch.tooltip.split('\n').map(description));
        choices.set(branch.key,{row:details,buttons});
        section.append(details);
      }
      return section;
    }));
  }

  return {render(view) {
    panel.hidden = view?.mode !== 'wave_summons' || !view.branches.length;
    const branches = view?.branches;
    if (branches !== rendered) {
      rendered = branches;
      populate(branches ?? []);
    }
    const entry = choices.get(view?.branch);
    const button = entry?.buttons.get(view.branchPhase);
    if (button === active?.button) return;
    if (active) {
      active.row.removeAttribute('data-selected');
      active.button.setAttribute('aria-pressed','false');
    }
    active = button ? {row:entry.row,button} : null;
    if (active) {
      active.row.setAttribute('data-selected','');
      active.button.setAttribute('aria-pressed','true');
    }
  }};
}
