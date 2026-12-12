import {classes, tiles as definitions} from './definitions.mjs';
import {tileBlackboard} from './blackboard.mjs';
import {operatorVisual,operatorRange} from './operators.mjs';
import {createRouteOverlay} from './routeOverlay.mjs';
import {acquireMapVisuals,deviceId,paintAtlas} from './visuals.mjs';
import {reportDiagnostic} from '../api/diagnostics.mjs';

const cls=(...names)=>names.filter(Boolean).map(name=>classes[name]||'').filter(Boolean).join(' ');
const renamed={tile_start_cooperate:'tile_start',tile_end_cooperate:'tile_end',tile_fence_bound:'tile_fence',tile_rcm_operator:'tile_road',tile_rcm_crate:'tile_road'};

/** Pick an existing DOM parent, retaining the exact entity position as offsets.
 * Only the anchor is bounded; unknown/outside game coordinates are never fixed.
 */
export const defaultEmptyGrid = Object.freeze({rows:6,cols:10});

export function markerAnchor(x,y,rows,cols){
  if(!Number.isFinite(x)||!Number.isFinite(y)||x<0||y<0||x>=cols||y>=rows)return null;
  const col=Math.min(cols-1,Math.round(x)),row=Math.min(rows-1,Math.round(y));
  return {col,row,dx:x-col,dy:y-row};
}

/** Pure presentation: no network data channel, clocks, extrapolation or level files.
 * The caller owns freshness, session boundaries and policy. DOM identities survive
 * ordinary updates; only an unavailable board or a new session clears the scene.
 */
export function createDomMapRenderer(host, {portrait = (_, visual) => visual?.icon, emptyGrid, interaction,
  preferPortrait = false, deferOffscreen = false, adaptiveDepth = false, onRealTimeChange} = {}) {
  const doc=host.ownerDocument, root=host.attachShadow({mode:'open'});
  const note=host.closest('details.index-note');
  let view=doc.defaultView;
  const node=(tag,className,parent,text)=>{
    const element=doc.createElement(tag);element.className=className;
    if(text!==undefined)element.textContent=text;
    parent?.append(element);return element;
  };
  for(const file of ['./reference.css','./map.css','../components/switch.css']){
    const link=node('link','',root);link.rel='stylesheet';link.href=new URL(file,import.meta.url).href;
  }
  const controls=node('div','controls',root);
  function mapSwitch(label, checked = true) {
    const wrap=node('label','map-switch',controls);
    const input=node('input','',wrap);
    input.type='checkbox';
    input.setAttribute('role','switch');
    input.checked=checked;
    wrap.append(doc.createTextNode(label));
    return input;
  }
  const depth=mapSwitch('立体视图'), coords=mapSwitch('显示坐标');
  const realTime=onRealTimeChange && mapSwitch('实时渲染',false);
  const realTimeEnabled=()=>realTime?.checked ?? true;
  const viewport=node('div','viewport',root), sizer=node('div','sizer',viewport);
  if(deferOffscreen)viewport.classList.add('live-map-viewport');
  const scene=node('div','scene map_render_hover',sizer);
  scene.classList.toggle('static-map',!realTimeEnabled());
  const detail=node('pre','detail tile-inspection',root);
  detail.hidden = true;
  const cells=new Map(), markers=new Map();
  let shape='',session=null,selected=null,width=664,height=440,renderedTiles=null;
  let layoutDirty=true,fitWidth=0,extent=null,disposed=false,active=true;
  let fitFrame=0,depthOverride,flatTerrain=false;
  let offscreen=false, pendingView=null;
  let selectedOperator=null,lastView=null;
  let art=null, artLease, artKey, artGeneration=0, retryArtAfter=0;
  let routeOverlay=null;
  const rangeNodes=new Map();
  let annotations = new Map();
  // Perspective can project tall maps beyond the nominal scene rectangle.
  // Measure static tile geometry only after actual geometry/style changes,
  // never on ordinary entity updates. Resize reuses these unscaled bounds.
  const fit=()=>{
    if(disposed || !active || offscreen)return;
    const available=viewport.clientWidth-4;
    if(disposed || available<=0 || (!layoutDirty && fitWidth===available))return;
    if(layoutDirty){
      let left=0,top=0,right=width,bottom=height;
      if(!flatTerrain){
        scene.style.transform='scale(1)';scene.style.left='0px';scene.style.top='0px';
        const origin=scene.getBoundingClientRect();
        for(const cell of cells.values())for(const element of [cell.node,...cell.node.children]){
          if(element.classList.contains('live-unit') || element.classList.contains('preview-range'))continue;
          const box=element.getBoundingClientRect();
          left=Math.min(left,box.left-origin.left-2);top=Math.min(top,box.top-origin.top-2);
          right=Math.max(right,box.right-origin.left+2);bottom=Math.max(bottom,box.bottom-origin.top+2);
        }
      }
      extent={left,top,width:right-left,height:bottom-top};layoutDirty=false;
    }
    const scale=Math.min(1,available/extent.width);
    scene.style.transform=`scale(${scale})`;scene.style.left=-extent.left*scale+'px';scene.style.top=-extent.top*scale+'px';
    sizer.style.width=extent.width*scale+'px';sizer.style.height=extent.height*scale+'px';fitWidth=available;
    if(adaptiveDepth)scene.style.removeProperty('visibility');
  };
  function scheduleFit(){
    if(!active)return;
    if(!adaptiveDepth){fit();return;}
    if(disposed||offscreen||fitFrame)return;
    fitFrame=view.requestAnimationFrame(()=>{fitFrame=0;fit();});
  }
  let observer, visibility;
  // Off-screen 3D tile faces can still consume compositor time on every clock update.
  // Keep the last painted height for scrolling and paint the latest view on return.
  function observeVisibility([entry]) {
      if(disposed || !active || offscreen===!entry.isIntersecting)return;
      offscreen=!entry.isIntersecting;
      if(offscreen){
        viewport.style.containIntrinsicBlockSize=sizer.style.height || '300px';
        viewport.style.contentVisibility='hidden';
      }else{
        viewport.style.removeProperty('content-visibility');
        const pending=pendingView;
        pendingView=null;
        if(pending)update(pending.view,pending.session,pending.placeholderGrid);
        scheduleFit();
      }
  }
  function bindViewport(){
    observer=new view.ResizeObserver(scheduleFit);
    observer.observe(viewport);
    visibility=deferOffscreen && view.IntersectionObserver
      ? new view.IntersectionObserver(observeVisibility,{rootMargin:'64px'}) : null;
    visibility?.observe(viewport);
  }
  function moveViewport(){
    const next=host.ownerDocument.defaultView;
    if(!next || next===view)return;
    if(fitFrame)view.cancelAnimationFrame(fitFrame);
    fitFrame=0;
    observer.disconnect();
    visibility?.disconnect();
    view=next;
    offscreen=false;
    layoutDirty=true;
    viewport.style.removeProperty('content-visibility');
    routeOverlay?.moveViewport();
    bindViewport();
    if(pendingView){
      const pending=pendingView;
      pendingView=null;
      update(pending.view,pending.session,pending.placeholderGrid);
    }
    scheduleFit();
  }
  bindViewport();
  note?.addEventListener('breeze-note-document-changed',moveViewport);
  const refit=()=>{layoutDirty=true;scheduleFit();};
  for(const link of root.querySelectorAll('link'))link.onload=refit;
  scene.addEventListener('transitionend',event=>{if(event.target===scene.firstElementChild && event.propertyName==='transform')refit();});
  function applyDepth(enabled){
    const flat=adaptiveDepth && !enabled;
    if(scene.classList.contains('map_render_hover')!==enabled || flatTerrain!==flat)layoutDirty=true;
    flatTerrain=flat;
    scene.classList.toggle('map_render_hover',enabled);
    scene.classList.toggle('flat-live-terrain',flat);
  }
  depth.onchange=()=>{
    depthOverride=depth.checked;
    applyDepth(depth.checked);
    if(adaptiveDepth && lastView && !offscreen)update(lastView,session);
    refit();
  };
  coords.onchange=()=>scene.classList.toggle('hide-coords',!coords.checked);
  if(realTime)realTime.onchange=()=>{
    scene.classList.toggle('static-map',!realTime.checked);
    routeOverlay?.setAnimationEnabled(realTime.checked);
    onRealTimeChange();
  };
  function clear(){routeOverlay?.destroy();routeOverlay=null;scene.replaceChildren();cells.clear();markers.clear();rangeNodes.clear();annotations.clear();shape='';selected=null;selectedOperator=null;lastView=null;renderedTiles=null;layoutDirty=true;detail.hidden=true;detail.textContent='';}
  function showRoutes(routes = [], selectRoute) {
    if(active)routeOverlay?.update(routes,selectRoute);
  }
  function drawRange(){
    if (interaction) return;
    const item=lastView?.markers.find(item=>`${item.kind}:${item.id}`===selectedOperator);
    const result=item?operatorRange(item):null;
    const wanted=new Set();
    for(const point of result?.cells||[]){
      const key=`${point.row}:${point.col}`,cell=cells.get(key);if(!cell)continue;
      wanted.add(key);
      if(!rangeNodes.has(key))rangeNodes.set(key,node('span','preview-range',cell.node));
    }
    for(const [key,overlay] of rangeNodes)if(!wanted.has(key)){overlay.remove();rangeNodes.delete(key);}
    if(!item)selectedOperator=null;
  }
  function show(cell){
    if (!cell.tile) return;
    if (interaction) { interaction.onTile?.(cell.tile, cell.node); return; }
    cells.get(selected)?.node.classList.remove('selected');selected=cell.key;cell.node.classList.add('selected');
    const t=cell.tile,bb=tileBlackboard(t,'timeline');
    detail.hidden = false;
    detail.textContent=`(${t.col}, ${t.row}) · ${t.tileKey}\n高度 ${t.heightType??'未知'} · 建造类型 ${t.buildableType??'未知'} · 通行掩码 ${t.passableMask??'未知'}\n${bb.provenance}\nblackboard: ${JSON.stringify(bb.board.entries)}${bb.board.issues.length?'\n'+bb.board.issues.join('；'):''}\n地块许可不等于此刻可部署；参数不等于当前地块模式。`;
  }
  function decorate(cell,t){
    const key=t.tileKey,original=definitions[key],imported=art?.visuals?.tiles[key];
    const kind=imported?.render_as||original?.render_as||renamed[key]||key;
    const geometry=imported?.geometry_as||key;
    const definition=original||definitions[kind]||{};
    const high=t.heightType===1||t.heightType==='HIGHLAND';
    const block=(high&&geometry!=='tile_flystart')||['tile_passable_wall','tile_passable_wall_forbidden'].includes(geometry);
    const box=['tile_start','tile_end','tile_flystart','tile_crate','tile_start_cooperate','tile_end_cooperate'].includes(geometry);
    const hole=['tile_hole','tile_deepwater','tile_deepsea'].includes(geometry),fence=['tile_fence','tile_fence_bound'].includes(geometry);
    const allowed=['MELEE','RANGED','ALL'].includes(t.buildableType)||(typeof t.buildableType==='number'&&t.buildableType>0);
    const tile=cell.node;
    tile.className=cls('tile',kind,block&&'tile_block',box&&'tile_box',hole&&'tile_hole',fence&&'tile_fence',allowed&&key!=='tile_crate'&&'tile_deployable')+(selected===cell.key?' selected':'');
    tile.style.zIndex=5900-10*t.row;tile.dataset.key=key;tile.setAttribute('aria-label',`${t.col},${t.row} ${key}`);
    // Only decorative children change. Preserve attached entity nodes and focus.
    for(const child of [...tile.children])if(!child.classList.contains('live-unit')&&!child.classList.contains('preview-range')&&!child.classList.contains('map-annotation'))child.remove();
    if(block||box||hole||fence)for(const face of ['tile_box_left','tile_box_top','tile_box_right'])node('span',cls(face),tile);
    let index=0;
    const overlay=(type,text,options=[])=>{const e=node('span',cls('tile_overlay',type,...options,options.includes('content_on_top')&&'tile_block_overlay','enable_animation'),tile,text);e.style.zIndex=5900-10*t.row+(++index);return e;};
    const bb=tileBlackboard(t,'timeline');
    if(imported?.tint){
      const layer=node('span','map-tile-art',tile);
      layer.dataset.motif=imported.motif || '';
      layer.style.setProperty('--map-tile-tint',imported.tint);
      layer.setAttribute('aria-hidden','true');
    }
    if(imported?.symbol){
      const glyph=node('span','map-tile-symbol atlas-art',tile);
      paintAtlas(glyph,art,art.visuals.symbols[imported.symbol]);
    }
    if(definition.effect){
      if(!key.startsWith('tile_yinyang')||bb.yinYang||key==='tile_yinyang_switch')overlay(definition.effect,undefined,[block&&'content_on_top',box&&'content_on_box',bb.yinYang]);
      else node('span','unknown',tile,'?');
    }
    if(!['tile_hole','tile_empty','tile_deepwater','tile_smog'].includes(key)&&(block||!definition.content)){
      const e=overlay('coord',String.fromCharCode(65+t.row)+(t.col+1),[block&&'content_fade_out_perspective']);e.dataset.coordinate='';
    }
    if(definition.content)overlay('content',definition.content,[block&&definition.content_on_top&&'content_on_top',box&&definition.content_on_top&&'content_on_box',key==='tile_hole'&&'content_fade_out_perspective']);
    if(key==='tile_grvtybtn')overlay('button_tile_grvtybtn',bb.gravity);
    if(allowed&&key!=='tile_crate')overlay('deployable',undefined,[block&&'content_on_top']);
    tile.title=`${key} · (${t.col}, ${t.row})${imported?.legend?' · '+imported.legend:''}${!definitions[key]&&!imported?' · 专属样式未知':''}`;
  }
  function loadArt(id) {
    const key=id || '';
    if(artKey===key && (!retryArtAfter || performance.now()<retryArtAfter))return;
    artKey=key;
    retryArtAfter=0;
    const generation=++artGeneration;
    artLease?.release();
    artLease=null;
    art=null;
    renderedTiles=null;
    for(const cell of cells.values())cell.signature=null;
    void acquireMapVisuals(key).then(lease=>{
      if(disposed||generation!==artGeneration){lease.release();return;}
      artLease=lease;
      art=lease.value;
      if(active)delete scene.dataset.visuals;
      renderedTiles=null;
      for(const cell of cells.values())cell.signature=null;
      layoutDirty=true;
      if(lastView && !pendingView)update(lastView,session);
    }).catch(error=>{
      if(!disposed&&generation===artGeneration){
        void reportDiagnostic('ui.asset_unavailable',error);
        if(active)scene.dataset.visuals='unavailable';
        retryArtAfter=performance.now()+30000;
      }
    });
  }
  function releaseArt(){
    artGeneration++;
    artLease?.release();
    artLease=art=artKey=null;
    retryArtAfter=0;
  }
  function update(view,nextSession,placeholderGrid = emptyGrid){
    if(!active)return;
    const placeholder = !view.available && Boolean(placeholderGrid);
    // Reveal the host first so the observer can see an expanded map's viewport.
    host.hidden = !view.available && !placeholder;
    if (host.hidden) { pendingView = null; clear(); return; }
    if(offscreen){pendingView={view,session:nextSession,placeholderGrid};return;}
    if(session!==nextSession){clear();session=nextSession;}

    const {rows, cols} = placeholder ? placeholderGrid : view;
    if(adaptiveDepth){
      const dense=rows*cols>=192 || Math.max(rows,cols)>24;
      depth.checked=depthOverride??!dense;
      applyDepth(depth.checked);
    }
    const nextShape = `${rows}:${cols}:${placeholder}`;
    if (shape !== nextShape) {
      clear();
      shape = nextShape;
      width = Math.max(664, cols * 50 + 100);
      height = rows * 50 + 94;
      if (placeholder) {
        scene.setAttribute('role', 'img');
        scene.setAttribute('aria-label', '空棋盘，暂无地图数据');
      } else {
        scene.removeAttribute('role');
        scene.removeAttribute('aria-label');
      }

      scene.style.width = width + 'px';
      scene.style.height = height + 'px';
      if(adaptiveDepth)scene.style.visibility='hidden';
      const grid = node('div', cls('tile_rows'), scene);
      for (let row = 0; row < rows; row++) {
        const line = node('div', cls('tile_row'), grid);
        for (let col = 0; col < cols; col++) {
          const wrap = node('div', cls('tile_wrapper'), line);
          const tile = node('div', cls('tile'), wrap);
          const key = `${row}:${col}`;
          const cell = {key, node: tile, tile: null, signature: null};
          cells.set(key, cell);
          tile.dataset.cell = key;
          if (placeholder) {
            const coordinate = node('span', cls('tile_overlay', 'coord'), tile,
              String.fromCharCode(65 + row) + (col + 1));
            coordinate.dataset.coordinate = '';
          } else {
            tile.tabIndex = 0;
            tile.setAttribute('role', 'button');
            tile.onclick = () => show(cell);
            if (interaction?.onDrop) {
              tile.ondragover = event => {
                if (cell.tile && interaction.canDrop?.(cell.tile)) {
                  event.preventDefault();
                  event.dataTransfer.dropEffect = 'move';
                }
              };
              tile.ondrop = event => {
                if (!cell.tile || !interaction.canDrop?.(cell.tile)) return;
                event.preventDefault();
                interaction.onDrop(cell.tile, tile);
              };
            }
            tile.onkeydown = event => {
              if (event.key !== 'Enter' && event.key !== ' ') return;
              event.preventDefault();
              show(cell);
            };
          }
        }
      }
      routeOverlay=createRouteOverlay(grid,cols,rows);
      routeOverlay.setAnimationEnabled(realTimeEnabled());
    }
    if (placeholder) { scheduleFit(); return; }
    loadArt(view.snapshotId);
    if(renderedTiles!==view.tiles){
      for(const t of view.tiles){
        const cell=cells.get(`${t.row}:${t.col}`);if(!cell)continue;
        const geometryChanged=!cell.tile || cell.tile.tileKey!==t.tileKey || cell.tile.heightType!==t.heightType;
        const signature=JSON.stringify(t);cell.tile=t;
        if(cell.signature!==signature){
          if(geometryChanged)layoutDirty=true;
          decorate(cell,t);cell.signature=signature;if(selected===cell.key)show(cell);
        }
      }
      renderedTiles=view.tiles;
    }
    if(layoutDirty)scheduleFit();
    if(!realTimeEnabled() && !markers.size){lastView=view;return;}
    const wanted=new Set();
    for(const item of realTimeEnabled()?view.markers:[]){
      const anchor=markerAnchor(item.x,item.y,view.rows,view.cols);
      if(!anchor)continue;
      const {col,row,dx,dy}=anchor,cell=cells.get(`${row}:${col}`);
      if(!cell)continue;
      const key=`${item.kind}:${item.id}`;wanted.add(key);let marker=markers.get(key);
      if(!marker){marker=node('span','live-unit '+item.kind);markers.set(key,marker);}
      if(marker.parentNode!==cell.node)cell.node.append(marker);
      const source=view.sources[item.kind==='enemy'?'enemyLayout':'allyLayout'];
      const old=source.state==='last_known'||item.displayOld===true;
      const device=deviceId(item);
      const label=(item.kind==='enemy'?'敌':device?'装':'友')+(item.directionName||'');
      const visual=operatorVisual(item),icon=portrait(item,visual)||'';
      const sprite=device && !(preferPortrait && icon) && art?.visuals?.devices[device];
      const iconKey=sprite ? `${art.snapshotId}:${device}` : icon;
      // Rebuild only when identity/portrait changes, not every sampling frame.
      if(marker.dataset.icon!==iconKey){
        marker.replaceChildren();marker.dataset.icon=iconKey;
        marker.classList.toggle('portrait',Boolean(sprite||icon));
        if(sprite)paintAtlas(node('span','map-device-icon atlas-art',marker),art,sprite);
        else if(icon){const img=node('img','operator-icon',marker);img.alt=item.name||visual?.definition.name||String(item.id);img.referrerPolicy='no-referrer';img.onerror=()=>{img.hidden=true;marker.classList.add('portrait-failed');};img.src=icon;}
        marker.classList.remove('portrait-failed');
        node('span','unit-label',marker);
      }
      const caption=marker.querySelector('.unit-label');if(caption.textContent!==label)caption.textContent=label;
      const interactive = interaction?.onMarker && item.kind === 'ally';
      if(visual || interactive){
        const activate = () => {
          if (interactive) interaction.onMarker(item,marker);
          else { selectedOperator=key;drawRange(); }
        };
        marker.tabIndex=0;marker.setAttribute('role','button');marker.setAttribute('aria-label',`${item.name||visual?.definition.name}：${interactive?'部署选项':'查看配置范围'}`);
        marker.onclick=event=>{event.stopPropagation();activate();};
        marker.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();event.stopPropagation();activate();}};
      }else{marker.removeAttribute('tabindex');marker.removeAttribute('role');marker.removeAttribute('aria-label');marker.onclick=null;marker.onkeydown=null;}
      marker.style.opacity=old?'0.6':'1';
      marker.style.transform=`translate(${dx*52}px,${-dy*52}px)`+(flatTerrain?'':' translateZ(28px)');
      marker.title=interaction ? `${item.name} · ${item.directionName || ''}` :
        `${item.name||item.enemyId||item.characterId||item.id} · (${item.x}, ${item.y})\n${old?'旧 · ':''}来源 F${item.displayFrame??source.sourceFrame??'未知'}`;
    }
    for(const [key,marker] of markers)if(!wanted.has(key)){marker.remove();markers.delete(key);}
    lastView=view;drawRange();
  }
  function annotate(next) {
    if(!active)return;
    for (const [key, overlay] of annotations) if (!next.has(key)) { overlay.remove();annotations.delete(key); }
    for (const [key, value] of next) {
      if (!cells.has(key)) continue;
      const overlay = annotations.get(key) || node('span','map-annotation',cells.get(key).node);
      annotations.set(key,overlay);
      overlay.dataset.kind = value.kind;
      overlay.textContent = value.text ?? '';
      overlay.style.setProperty('--map-heat',String(value.heat ?? 0));
      overlay.setAttribute('aria-hidden','true');
    }
  }
  return {get realTimeEnabled(){return realTimeEnabled();},update,showRoutes,annotate,replayRoutes(){if(active)routeOverlay?.replay();},
    setActive(next){
      if(active===next || disposed)return;
      active=next;
      routeOverlay?.setActive(next);
      if(next){
        if(art)delete scene.dataset.visuals;
        else if(retryArtAfter)scene.dataset.visuals='unavailable';
        if(visibility){visibility.unobserve(viewport);visibility.observe(viewport);}
        scheduleFit();
      }else{
        if(fitFrame)view.cancelAnimationFrame(fitFrame);
        fitFrame=0;pendingView=null;
        releaseArt();
      }
    },
    destroy(){disposed=true;observer.disconnect();visibility?.disconnect();pendingView=null;releaseArt();
      note?.removeEventListener('breeze-note-document-changed',moveViewport);
      if(fitFrame)view.cancelAnimationFrame(fitFrame);routeOverlay?.destroy();root.replaceChildren();}};
}
