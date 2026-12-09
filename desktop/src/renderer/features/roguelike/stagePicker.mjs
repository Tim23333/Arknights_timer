import {createSearchIndex, normalizeStageSearch} from '../../shared/search/index.mjs';

const MAX_RESULTS = 12;
const fields = {
  identifiers:{values:row => [row.value, ...row.identifiers], weight:0.40, priority:true},
  name:{values:row => row.name, weight:0.55, pinyin:true},
  label:{values:row => [row.label, row.originalLabel], weight:0.05},
};

export function createStagePicker(root, {onSelect,onClear}) {
  const doc = root.ownerDocument;
  const events = new doc.defaultView.AbortController();
  const {signal} = events;
  const input = root.querySelector('input[type=search]');
  const toggle = root.querySelector('[data-stage-picker-toggle]');
  const list = root.querySelector('[role=listbox]');
  let options = [], browseOptions = [], displayed = [], selected = '', selectedLabel = '', active = -1;
  let marked = -1;
  let searchIndex, unavailableSelection;

  function setExpanded(open) {
    list.hidden = !open;
    input.setAttribute('aria-expanded',String(open));
    toggle.setAttribute('aria-expanded',String(open));
  }

  function setActive(index) {
    list.children[active]?.removeAttribute('data-active');
    active = index;
    const node = list.children[active];
    if (!node) {
      input.removeAttribute('aria-activedescendant');
      return;
    }
    node.setAttribute('data-active','');
    input.setAttribute('aria-activedescendant',node.id);
    node.scrollIntoView({block:'nearest',container:'nearest'});
  }

  function close() {
    setExpanded(false);
    setActive(-1);
  }

  function setSelection(value, label = '') {
    selected = value;
    const known = options.find(row => row.value === value);
    selectedLabel = known?.label ?? label;
    // A followed map may be known to the live game before it is in the local directory.
    unavailableSelection = value && !known && selectedLabel ? {value,label:selectedLabel,disabled:true} : undefined;
    input.value = selectedLabel;
    root.dataset.stageSelection = selected;
    close();
  }

  function setOptions(rows) {
    const query = input.value === selectedLabel ? undefined : input.value;
    options = rows;
    browseOptions = onClear ? [{value:'',label:'清除关卡选择'}, ...rows] : rows;
    searchIndex = undefined;
    input.disabled = toggle.disabled = !options.length;
    setSelection(selected,selectedLabel);
    if (query !== undefined) input.value = query;
  }

  function choose(row) {
    if (row.disabled) return;
    setSelection(row.value,row.value ? row.label : '');
    if (row.value) onSelect(row.value,row.label);
    else onClear();
  }

  function showChoices() {
    const query = input.value === selectedLabel ? '' : normalizeStageSearch(input.value);
    const choices = query ? getSearchIndex().search(query, {limit:MAX_RESULTS}) :
      unavailableSelection ? [unavailableSelection,...browseOptions] : browseOptions;
    setActive(-1);
    if (!choices.length || input.disabled) {
      close();
      return;
    }
    if (choices !== displayed) {
      displayed = choices;
      marked = -1;
      const fragment = doc.createDocumentFragment();
      for (const [index, row] of choices.entries()) {
        const node = doc.createElement('div');
        node.id = `${list.id}-${index}`;
        node.dataset.stageOption = row.value;
        node.dataset.index = index;
        node.setAttribute('role','option');
        node.setAttribute('aria-selected','false');
        if (row.disabled) node.setAttribute('aria-disabled','true');
        node.textContent = row.label;
        fragment.append(node);
      }
      list.replaceChildren(fragment);
    }
    list.children[marked]?.setAttribute('aria-selected','false');
    marked = choices.findIndex(row => row.value === selected);
    list.children[marked]?.setAttribute('aria-selected','true');
    setExpanded(true);
    list.scrollTop = 0;
    if (!query && marked >= 0 && selected) setActive(marked);
  }

  function getSearchIndex() {
    return searchIndex ??= createSearchIndex(options, fields, {normalize:normalizeStageSearch});
  }

  function move(delta) {
    if (list.hidden) {
      showChoices();
      if (active >= 0) return true;
    }
    if (list.hidden) return false;
    const end = displayed.length - 1;
    setActive(active < 0 && delta < 0 ? end : Math.max(0,Math.min(active + delta,end)));
    return true;
  }

  function submit() {
    if (input.disabled) return;
    const exact = getSearchIndex().exact(input.value);
    if (exact.length === 1) {choose(exact[0]);return;}
    input.focus();
    showChoices();
  }

  input.addEventListener('input',event => {if (!event.isComposing) showChoices();},{signal});
  input.addEventListener('compositionend',showChoices,{signal});
  root.addEventListener('focusout',event => {if (!root.contains(event.relatedTarget)) close();},{signal});
  doc.addEventListener('pointerdown',event => {if (!list.hidden && !root.contains(event.target)) close();},{signal});
  toggle.addEventListener('click',() => {
    if (list.hidden) showChoices();
    else close();
    input.focus({preventScroll:true});
  },{signal});
  input.addEventListener('keydown',event => {
    if (event.isComposing) return;
    if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && move(event.key === 'ArrowDown' ? 1 : -1)) {
      event.preventDefault();
    } else if (event.key === 'Enter') {event.preventDefault();submit();}
    else if (event.key === ' ' && event.shiftKey && !list.hidden && active >= 0) {
      event.preventDefault();
      choose(displayed[active]);
    }
  },{signal});
  input.setAttribute('aria-keyshortcuts','Shift+Space');
  root.addEventListener('keydown',event => {
    if (event.isComposing || event.key !== 'Escape' || list.hidden) return;
    event.preventDefault();
    event.stopPropagation();
    close();
  },{signal});
  list.addEventListener('pointerdown',event => {
    if (event.pointerType === 'mouse' && event.target.closest('[data-stage-option]')) event.preventDefault();
  },{signal});
  list.addEventListener('click',event => {
    const option = event.target.closest('[data-stage-option]');
    if (!option) return;
    choose(displayed[Number(option.dataset.index)]);
    input.focus({preventScroll:true});
  },{signal});
  return {get value() {return selected;},setOptions,setSelection,close,submit,destroy:() => events.abort()};
}
