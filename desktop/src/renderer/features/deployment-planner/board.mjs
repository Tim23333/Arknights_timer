import {createMapRenderer, defaultEmptyGrid} from '../../shared/map/renderer.mjs';
import {cellKey, coordinate, directions, operatorRangePreview} from './model.mjs';
import {portraitUrl} from './toolbox.mjs';

const arrows = ['↑','→','↓','←'];

export function createPlanningBoard(panel, callbacks) {
  const find = key => panel.querySelector(`[data-deploy-${key}]`);
  const doc = panel.ownerDocument, host = find('board'), wrap = find('map-wrap'), actions = find('map-actions');
  const view = doc.defaultView;
  let selection = null, pending = null, inspected = null, drag = null, state = null, heat = new Map(), active = true;
  const resize = new ResizeObserver(positionActions);
  resize.observe(wrap);
  const map = createMapRenderer(host,{
    portrait:item => portraitUrl(state?.catalog.units[item.characterId],state?.catalog.snapshotId),
    interaction:{
      onTile,
      onMarker:inspect,
      canDrop:tile => Boolean(drag && callbacks.canDeploy(drag,tile)),
      onDrop(tile,anchor) {selection = drag;drag = null;onTile(tile,anchor);},
    },
  });

  function positionActions() {
    if (!active) return;
    const anchor = pending?.anchor ?? inspected?.anchor;
    if (!anchor?.isConnected || actions.hidden) return;
    const rect = anchor.getBoundingClientRect(), root = wrap.getBoundingClientRect();
    const bound = (value,size,limit) => Math.max(size/2,Math.min(limit-size/2,value));
    actions.style.left = `${bound(rect.left+rect.width/2-root.left,actions.offsetWidth,root.width)}px`;
    actions.style.top = `${bound(rect.top+rect.height/2-root.top,actions.offsetHeight,root.height)}px`;
  }

  function redrawOverlay() {
    const annotations = new Map(heat);
    if (!selection && !pending && !inspected) {
      for (const marker of state?.board.markers ?? []) {
        const item = marker.planItem;
        if (!item || marker.fixed) continue;
        const config = callbacks.configFor(item.unit,item);
        if (!config?.skill) continue;
        for (const point of operatorRangePreview(state.catalog,item.unit,config,item,item.direction,true)) {
          const key = cellKey(point);
          if (!annotations.has(key)) annotations.set(key,{kind:'skill'});
        }
      }
    }
    if (state && selection && !pending) {
      for (const tile of state.board.tiles) if (callbacks.canDeploy(selection,tile)) annotations.set(cellKey(tile),{kind:'legal'});
    }
    if (inspected || pending) {
      const current = pending ?? inspected;
      const item = current.item ?? current.tile;
      const unit = pending ? selection?.unit ?? item.unit : item.unit;
      const config = callbacks.configFor(unit,item);
      if (config) {
        const direction = current.direction ?? item.direction ?? 1;
        const kind = inspected?.skill ? 'skill' : 'normal';
        for (const point of operatorRangePreview(state.catalog,unit,config,item,direction,Boolean(inspected?.skill))) {
          annotations.set(cellKey(point),{kind});
        }
      }
    }
    map.annotate(annotations);
  }

  function close() {
    pending = inspected = null;
    actions.hidden = true;
    actions.replaceChildren();
  }

  function cancel() {
    const anchor = pending?.anchor ?? inspected?.anchor;
    const previous = selection;
    close();
    selection = drag = null;
    callbacks.changed();
    if (previous) [...find('squad').children].find(node => node.dataset.unit === previous.unit &&
      (node.dataset.owner ?? '') === (previous.owner ?? ''))?.focus({preventScroll:true});
    else if (anchor?.isConnected) anchor.focus({preventScroll:true});
    redrawOverlay();
  }

  function button(parent,text,label,action) {
    const node = doc.createElement('button');
    node.className = 'button';
    node.type = 'button';
    node.textContent = text;
    node.setAttribute('aria-label',label);
    node.title = label;
    node.addEventListener('click',action);
    parent.append(node);
    return node;
  }

  function choose(direction) {
    const draft = pending;
    if (!draft) return;
    const unit = selection;
    close();
    selection = null;
    if (draft.item) callbacks.turn(draft.item,direction);
    else callbacks.place(unit,draft.tile,direction);
    callbacks.changed();
    if (!state) return;
    const key = state.key;
    const cell = cellKey(draft.item ?? draft.tile);
    const focusMarker = () => {
      const marker = host.shadowRoot.querySelector(`[data-cell="${cell}"] .live-unit`);
      marker?.focus({preventScroll:true});
      return Boolean(marker);
    };
    if (focusMarker()) return;
    draft.anchor?.focus({preventScroll:true});
    const focused = host.shadowRoot.activeElement ?? doc.activeElement;
    view.requestAnimationFrame(() => {
      if (active && state?.key === key && (host.shadowRoot.activeElement ?? doc.activeElement) === focused) focusMarker();
    });
  }

  function compass(draft) {
    pending = draft;
    inspected = null;
    const buttons = doc.createElement('div');
    buttons.className = 'deploy-compass';
    buttons.setAttribute('role','group');
    buttons.setAttribute('aria-label',`选择 ${coordinate(draft.item ?? draft.tile)} 的部署朝向`);
    const cancelButton = button(buttons,'×','取消朝向选择',cancel);
    cancelButton.classList.add('deploy-cancel');
    directions.forEach((name,index) => {
      const control = button(buttons,arrows[index],`朝${name}`,() => choose(index));
      control.dataset.facing = index;
      control.addEventListener('pointerenter',() => {draft.direction = index;redrawOverlay();});
      control.addEventListener('focus',() => {draft.direction = index;redrawOverlay();});
    });
    actions.replaceChildren(buttons);
    actions.hidden = false;
    positionActions();
    cancelButton.focus({preventScroll:true});
    redrawOverlay();
  }

  function onTile(tile, anchor) {
    if (!selection && (pending || inspected)) {cancel();return;}
    if (!selection) return;
    if (!callbacks.canDeploy(selection,tile)) {
      if (pending) {cancel();return;}
      callbacks.status(`${coordinate(tile)} 当前不可部署`);
      return;
    }
    compass({tile,anchor,direction:1});
  }

  function inspect(marker, anchor) {
    selection = null;
    close();
    const item = marker.planItem;
    const config = callbacks.configFor(item.unit,item);
    inspected = {item,anchor,skill:Boolean(config?.skill)};
    actions.classList.add('deploy-toolbar');
    const label = doc.createElement('strong');
    label.textContent = marker.name;
    actions.append(label);
    if (config?.skill) {
      const skill = button(actions,'技能范围','切换技能范围',() => {
        inspected.skill = !inspected.skill;
        skill.setAttribute('aria-pressed',String(inspected.skill));
        redrawOverlay();
      });
      skill.setAttribute('aria-pressed','true');
    }
    if (!marker.fixed) {
      button(actions,'转向','调整朝向',() => compass({item,anchor,direction:item.direction}));
      button(actions,'撤退','撤下干员',() => {cancel();callbacks.withdraw(item);});
    }
    button(actions,'×','关闭部署选项',cancel);
    actions.hidden = false;
    positionActions();
    actions.querySelector('button')?.focus({preventScroll:true});
    callbacks.changed();
    redrawOverlay();
  }

  function outside(event) {
    const path = event.composedPath();
    if ((pending || inspected) && !path.includes(wrap) && !path.includes(find('squad'))) {
      close();
      callbacks.changed();
    }
  }
  doc.addEventListener('pointerdown',outside);
  host.shadowRoot.addEventListener('transitionend',positionActions);
  panel.addEventListener('keydown',event => {
    const direction = ['ArrowUp','ArrowRight','ArrowDown','ArrowLeft'].indexOf(event.key);
    if (event.key === 'Escape' && (selection || pending || inspected)) {
      event.preventDefault();
      event.stopPropagation();
      cancel();
    } else if (direction >= 0 && pending && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      choose(direction);
    }
  });

  return {
    setActive(next) { active = next; map.setActive(next); },
    update(next, showEmptyGrid = false) {
      if (state?.key !== next?.key) {close();selection = drag = null;heat = new Map();}
      state = next;
      map.update(next?.board ?? {available:false},next?.key,showEmptyGrid ? defaultEmptyGrid : null);
      redrawOverlay();
    },
    select(next) {
      close();
      selection = selection?.unit === next.unit && selection?.owner === next.owner && selection?.card === next.card ? null : next;
      callbacks.changed();
      redrawOverlay();
    },
    get selected() {return selection;},
    get focusedPlacement() {return pending?.item ?? inspected?.item;},
    get routing() {return !selection && !pending;},
    dragStart(next,event) {
      drag = selection = next;
      close();
      event.dataTransfer.setData('text/plain',next.unit);
      event.dataTransfer.effectAllowed = 'move';
      callbacks.changed();
    },
    dragEnd() {drag = null;callbacks.changed();},
    routeDisplay(routes, select, heatmap) {
      heat = heatmap;
      map.showRoutes(routes,select);
      redrawOverlay();
    },
    replayRoutes() {map.replayRoutes();},
    cancel,
    destroy() {resize.disconnect();doc.removeEventListener('pointerdown',outside);map.destroy();},
  };
}
