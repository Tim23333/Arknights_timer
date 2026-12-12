import {cleanConditions,resolveConditions,resolveNodeConditions} from './conditionsModel.mjs';
import {createRunConditionStore} from './conditionsStore.mjs';
import {failureText,reportDiagnostic} from '../../shared/api/diagnostics.mjs';
import {conditionRelicImages, renderConditionRelics} from './conditionRelics.mjs';

const edited = settings => Object.keys(settings.run).some(key => key !== 'follow') || Object.keys(settings.node).length > 0;
const usesOverrides = settings => settings.run.follow !== true && edited(settings);
const scopeKey = scope => scope && JSON.stringify([scope.runId,scope.storageId,scope.runUid,scope.ambiguous,scope.generation,
  scope.editMode,scope.sessionId,scope.nodeSlot,scope.levelId,scope.variant]);
const runKey = scope => scope && JSON.stringify([scope.runId,scope.storageId,scope.topic,scope.generation]);
const rank = difficulty => difficulty <= 5 ? 1 : difficulty <= 11 ? 2 : 3;
const utopia = 'rogue_6_variation_7';

export function createRoguelikeConditionWorkspace(doc, {loadStage,onApply,onPreviewChange,feedback}) {
  const dialog = doc.getElementById('roguelike-conditions-dialog');
  const form = dialog.querySelector('form');
  const content = form.querySelector('[data-condition-fields]');
  const parameters = form.querySelector('[data-condition-parameters]');
  const follow = form.querySelector('[data-condition-follow]');
  const note = form.querySelector('[data-condition-note]');
  const save = form.querySelector('[data-condition-save]');
  const reset = form.querySelector('[data-condition-reset]');
  const store = createRunConditionStore({storage:() => doc.defaultView.localStorage});
  let scope, key, saved, inputsKey, previewJob, editJob, trigger, loaded, draft, savingJob;
  let readJob, pending, editRecord, verificationKey, verifiedRunKey, verificationJob, verifyAfter = 0;
  let previewRun;

  function element(tag, parent, text, className) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  function select(parent, label, choices, value, change, liveValue) {
    const host = element('label',parent,label);
    const dropdown = element('select',host);
    let options = dropdown;
    if (liveValue !== undefined) {
      const live = element('optgroup',dropdown);
      live.label = '实况';
      element('option',live,liveValue).value = '';
      options = element('optgroup',dropdown);
      options.label = '手动';
    }
    for (const [id,name] of choices) {
      const option = element('option',options,name);
      option.value = id;
    }
    dropdown.value = value ?? '';
    dropdown.onchange = () => change(dropdown.value);
    return dropdown;
  }

  function setValue(target,name,value) {
    if (value === '') delete target[name];
    else target[name] = value;
  }

  function syncEditControls() {
    for (const fieldset of form.querySelectorAll('[data-condition-edit]')) fieldset.disabled = follow.checked;
  }

  function renderForm(options, resource, images) {
    content.replaceChildren();
    parameters.replaceChildren();
    const effects = element('fieldset',content,null,'roguelike-condition-effects');
    effects.dataset.conditionEdit = '';
    effects.setAttribute('aria-label','主题效果选项');
    const relics = element('section',content,null,'condition-relics');
    renderConditionRelics(element,relics,options.relics,{
      held:new Map(scope.inputs.relics.map(({id,count}) => [id,count])),
      overrides:new Map((draft.run.relics ?? []).map(({id,count}) => [id,count])),
      images,change: value => {draft.run.relics = value;},
    });
    select(parameters,'难度',options.difficulties.map(level => [level,String(level)]),draft.run.difficulty,
      value => {setValue(draft.run,'difficulty',value === '' ? '' : Number(value));drawEffects();},
      String(scope.inputs.difficulty ?? '—'));
    if (options.hasDifficultyMode) select(parameters,'探索模式',[['normal','常规'],['deepseek','深入探索']],
      draft.run.difficultyMode, value => {setValue(draft.run,'difficultyMode',value);drawEffects();},
      scope.inputs.difficultyMode === 'deepseek' ? '深入探索' : '常规');
    if (!resource) return;
    const floorLabel = floor => `第 ${floor} 层`;
    select(parameters,'层数',Array.from({length:options.floors},(_,i) => [i+1,floorLabel(i+1)]),
      draft.node.floor,value => setValue(draft.node,'floor',value === '' ? '' : Number(value)),
      scope.inputs.floor == null ? '—' : floorLabel(scope.inputs.floor));
    if (scope.sessionId && resource.stage.config?.elite_mods) select(parameters,'作战模式',
      [['normal','普通作战'],['elite','紧急作战']],draft.node.variant,value => setValue(draft.node,'variant',value),
      scope.inputs.variant === 'elite' ? '紧急作战' : '普通作战');
    const liveEffects = options.effects.filter(item => scope.inputs.effects.includes(item.id) || scope.inputs.effects.includes(item.choice));
    const effectSelect = select(parameters,'主题效果',[['custom','手动设置']],draft.node.effects ? 'custom' : '',value => {
      if (value) draft.node.effects = [...scope.inputs.effects];
      else {delete draft.node.effects;delete draft.node.gold;}
      drawEffects();
    },[...new Set(liveEffects.map(item => item.name))].join('、') || '无');
    effectSelect.title = effectSelect.selectedOptions[0]?.textContent ?? '';
    function drawEffects() {
      effects.replaceChildren();
      if (!resource || !draft.node.effects) return;
      const grade = draft.run.difficultyMode === 'deepseek' ? 0 : draft.run.difficulty ?? scope.inputs.difficulty ?? 0;
      const available = options.effects.filter(item => !item.rank || item.rank === rank(grade) || item.id === 'rogue_5_wrath_8_d');
      const draftEffects = new Set(draft.node.effects.map(id => options.effects.find(item => item.id === id)?.choice ?? id));
      for (const [group,max] of Object.entries(options.groups)) {
        const items = available.filter(item => item.group === group);
        if (!items.length) continue;
        if (max === 1) {
          const currentChoice = () => items.find(item => draftEffects.has(item.choice))?.choice;
          select(effects,group,[['','无'],...items.map(item => [item.choice,item.name])],currentChoice(),value => {
            const previous = currentChoice();
            for (const item of items) draftEffects.delete(item.choice);
            if (value) draftEffects.add(value);
            draft.node.effects = [...draftEffects];
            if (previous === utopia || value === utopia) drawEffects();
          });
        } else renderEffectChecks(effects,group,items,max,draftEffects);
      }
      if (draftEffects.has(utopia)) {
        const label = element('label',effects,'源石锭');
        const gold = element('input',label);
        gold.type='number';gold.min='0';gold.max='100';gold.step='1';
        gold.placeholder = scope.inputs.gold == null ? '输入源石锭数量' : String(Math.min(scope.inputs.gold,100));
        gold.value = draft.node.gold ?? '';
        gold.required = scope.inputs.gold == null;
        gold.oninput = () => setValue(draft.node,'gold',gold.value === '' ? '' : gold.valueAsNumber);
      }
    }
    drawEffects();
  }

  function renderEffectChecks(host,group,items,max,selected) {
    const fields = element('fieldset',host);
    element('legend',fields,group);
    const checks = [];
    const refresh = () => {
      const count = items.filter(item => selected.has(item.choice)).length;
      for (const {input,item} of checks) {
        input.checked = selected.has(item.choice);
        input.disabled = !input.checked && count >= max && !items.some(other =>
          item.exclusive && other.exclusive === item.exclusive && selected.has(other.choice));
      }
    };
    for (const item of items) {
      const label = element('label',fields, null, 'check');
      const input = element('input',label);
      input.type = 'checkbox';
      label.append(item.name);
      if (item.detail) label.title = item.detail;
      checks.push({input,item});
      input.onchange = () => {
        if (input.checked) {
          for (const other of items) if (item.exclusive && other.exclusive === item.exclusive) selected.delete(other.choice);
          selected.add(item.choice);
        } else selected.delete(item.choice);
        draft.node.effects = [...selected];
        refresh();
      };
    }
    refresh();
  }

  function inputsFor(settings) {
    const inputs = resolveConditions(scope,settings);
    if (!inputs.effects.includes(utopia)) delete inputs.gold;
    return {...inputs,configured:true};
  }

  async function calculate(activeScope, inputs, signal, resource) {
    const current = resource ?? await loadStage(activeScope,signal);
    const enemies = await current.engine.calculateConditionPreview(current.stage,inputs,signal);
    return {...enemies,snapshotId:current.snapshotId,tomimiReference:true,configured:true};
  }

  function applySaved() {
    const inputs = scope?.sessionId && saved && usesOverrides(saved) ? inputsFor(saved) : null;
    const nextKey = JSON.stringify([key,scope?.conditions,inputs]);
    if (inputsKey === nextKey) return;
    inputsKey = nextKey;
    previewJob?.abort();
    if (!inputs) {onApply(null);return;}
    const activeScope = scope;
    const job = previewJob = new AbortController();
    calculate(activeScope,inputs,job.signal).then(preview => {
      if (!job.signal.aborted) onApply({scope:activeScope,inputs,preview});
    }).catch(error => {
      if (job.signal.aborted) return;
      onApply(null);
      feedback?.fail('恢复肉鸽条件失败','ui.action_failed',error,feedback.scope?.());
    });
  }

  function loadSaved() {
    readJob?.abort();
    saved = null;
    applySaved();
    if (!scope?.sessionId) return null;
    const job = readJob = new AbortController();
    const activeScope = scope, activeKey = key;
    return store.read(activeScope,job.signal).then(record => {
      if (job.signal.aborted || key !== activeKey) return null;
      saved = record.settings;
      applySaved();
      return record;
    }).catch(error => {
      if (!job.signal.aborted) feedback?.fail('读取肉鸽条件失败','ui.action_failed',error,feedback.scope?.());
      return null;
    });
  }

  function previewInputs(target, source) {
    const runKey = source ? JSON.stringify(source) : null;
    if ((previewRun?.key ?? null) !== runKey) {
      previewRun?.job?.abort();
      previewRun = runKey ? {key:runKey} : null;
    }
    if (!target) return null;
    if (source?.runId !== target.runId || source.topic !== target.topicId) return target;
    if (previewRun && !previewRun.settings && !previewRun.job && Date.now() >= (previewRun.retryAt ?? 0)) {
      const entry = previewRun;
      const job = entry.job = new AbortController();
      store.readPreview(source,job.signal).then(settings => {
        if (job.signal.aborted) return;
        entry.settings = settings;
        onPreviewChange();
      }).catch(error => {
        if (job.signal.aborted) return;
        entry.retryAt = Date.now() + 5000;
        void reportDiagnostic('ui.action_failed',error,feedback?.scope?.());
      }).finally(() => {if (entry.job === job) entry.job = null;});
    }
    return {...target,inputs:resolveNodeConditions(target,previewRun?.settings)};
  }

  function open(button) {
    if (!scope || dialog.open) return;
    trigger = button;
    dialog.showModal();
    void loadEditor();
  }

  async function loadEditor(carriedRun) {
    editJob?.abort();
    const job = editJob = new AbortController();
    const activeKey = key, activeScope = scope;
    loaded = null;
    draft = carriedRun ? {run:carriedRun,node:{}} : null;
    content.replaceChildren();
    parameters.replaceChildren();
    save.disabled = reset.disabled = follow.disabled = true;
    note.textContent = '正在载入当前主题的条件';
    try {
      const [engine,resource,record,images] = await Promise.all([
        import('../stage-simulator/original/entry.mjs'),
        activeScope.levelId ? loadStage(activeScope,job.signal).catch(error => {
          job.signal.throwIfAborted();
          void reportDiagnostic('ui.asset_unavailable',error,feedback?.scope?.());
          return null;
        }) : null,
        pending?.then(value => value ?? store.read(activeScope,job.signal)) ?? store.read(activeScope,job.signal),
        conditionRelicImages().catch(() => new Map()),
      ]);
      if (job.signal.aborted || key !== activeKey) return;
      editRecord = record;
      draft = cleanConditions({run:carriedRun ?? record.settings.run,node:resource ? record.settings.node : undefined});
      const options = engine.getConditionOptions(scope.topic);
      if (!options) throw new Error('该主题没有可用的条件规则');
      loaded = {resource};
      follow.checked = draft.run.follow ?? !edited(draft);
      draft.run.follow = follow.checked;
      renderForm(options,resource,images);
      syncEditControls();
      note.textContent = record.durable ? '' : '当前只能在本次连接内保留设置。';
      save.disabled = reset.disabled = follow.disabled = false;
    } catch (error) {
      if (!job.signal.aborted) note.textContent = failureText(error,'无法打开本局条件');
    }
  }

  async function commit(value) {
    if (!loaded || !scope || savingJob === editJob) return;
    const activeScope = scope, activeKey = key, job = editJob;
    const {resource} = loaded;
    const writeScope = resource ? activeScope : {...activeScope,editMode:'run',nodeKey:null,nodeSlot:null};
    const settings = cleanConditions(resource ? value : {run:value.run});
    const inputs = activeScope.sessionId && resource && usesOverrides(settings) ? inputsFor(settings) : null;
    let revisionConflict = false;
    savingJob = job;
    save.disabled = reset.disabled = follow.disabled = true;
    note.textContent = '正在应用条件';
    try {
      const matchingResource = !scope.conditions?.configuration || scope.conditions.configuration === resource?.configuration;
      const preview = inputs && await calculate(activeScope,inputs,job.signal,matchingResource ? resource : undefined);
      if (job.signal.aborted || activeKey !== key) return;
      const written = await store.write(writeScope,settings,editRecord,job.signal);
      if (job.signal.aborted || activeKey !== key) return;
      pending = writeScope === activeScope || !activeScope.levelId ? Promise.resolve(written) : null;
      saved = settings;
      if (previewRun) {
        previewRun.job?.abort();
        previewRun = null;
      }
      previewJob?.abort();
      inputsKey = JSON.stringify([key,activeScope.conditions,inputs]);
      onApply(inputs ? {scope:activeScope,inputs,preview} : null);
      dialog.close();
      onPreviewChange();
    } catch (error) {
      if (!job.signal.aborted) {
        revisionConflict = error?.status === 409;
        if (revisionConflict) pending = loadSaved();
        note.textContent = failureText(error,'保存本局条件失败');
      }
    } finally {
      if (savingJob === job) savingJob = null;
      if (job === editJob) {
        save.disabled = reset.disabled = revisionConflict;
        follow.disabled = false;
      }
    }
  }

  form.onsubmit = event => {event.preventDefault();void commit(draft);};
  follow.onchange = () => {
    if (!draft) return;
    draft.run.follow = follow.checked;
    syncEditControls();
  };
  reset.onclick = () => void commit({});
  dialog.querySelectorAll('[data-condition-close]').forEach(button => {button.onclick = () => dialog.close();});
  dialog.addEventListener('close',() => {
    editJob?.abort();
    if (trigger?.isConnected) trigger.focus();
    else doc.getElementById('roguelike-condition-button')?.focus();
  });

  function suspend() {
    readJob?.abort();
    verificationJob?.abort();
    previewJob?.abort();
    previewRun?.job?.abort();
    editJob?.abort();
    scope = key = saved = inputsKey = previewRun = null;
    verificationKey = null;
    verificationJob = null;
    pending = null;
    if (dialog.open) dialog.close();
  }

  return {open, previewInputs, suspend, update(next, verification) {
    const nextVerificationKey = verification && JSON.stringify(verification);
    if (nextVerificationKey !== verificationKey) {
      verificationKey = nextVerificationKey;
      verificationJob?.abort();
      verificationJob = null;
      verifyAfter = 0;
    }
    if (verification && verificationKey !== verifiedRunKey && !verificationJob && Date.now() >= verifyAfter) {
      const job = verificationJob = new AbortController();
      store.verify(verification,job.signal).then(() => {
        if (!job.signal.aborted) verifiedRunKey = nextVerificationKey;
      }).catch(error => {
        if (job.signal.aborted) return;
        verifyAfter = Date.now() + 1000;
        feedback?.fail('核验肉鸽标识号失败','ui.action_failed',error,feedback.scope?.());
      }).finally(() => {if (verificationJob === job) verificationJob = null;});
    }
    const nextKey = scopeKey(next);
    const sameRun = next && runKey(scope) === runKey(next);
    scope = next;
    if (nextKey !== key) {
      key = nextKey;
      pending = loadSaved();
      if (dialog.open) {
        if (sameRun) void loadEditor(draft?.run);
        else {editJob?.abort();dialog.close();}
      }
    }
    applySaved();
  }, destroy: suspend};
}
