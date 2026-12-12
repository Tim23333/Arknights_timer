import {tiles as definitions} from './definitions.mjs';
import {tileBlackboard} from './blackboard.mjs';
import {resourceUrl} from '../resources/catalog.mjs';

const aliases = {
  tile_start_cooperate:'tile_start', tile_end_cooperate:'tile_end', tile_fence_bound:'tile_fence',
  tile_rcm_operator:'tile_road', tile_rcm_crate:'tile_road',
};
const entrances = new Set(['tile_start','tile_end','tile_flystart']);
const holes = new Set(['tile_hole','tile_deepwater','tile_deepsea']);
const effectInk = {
  effect_buff:'#e1ad50', effect_grass:'#81ac65', effect_infection:'#b96842', effect_volcano:'#d98138',
  effect_volspread:'#ac4e40', effect_corrosion:'#b28c49', effect_shallowwater:'#6fabc5',
  effect_deepwater:'#4783a2', effect_smog:'#97a199', effect_poison:'#9a65a4', effect_ice:'#99d5ed',
  effect_reed:'#b4a361', effect_mire:'#92826e', effect_ristar_road:'#9e855e', effect_crate:'#748185',
};

export function describeTile(tile, art, depth) {
  const key = tile.tileKey;
  const imported = art?.visuals?.tiles[key];
  const kind = imported?.render_as || definitions[key]?.render_as || aliases[key] || key;
  const geometry = aliases[imported?.geometry_as || key] || imported?.geometry_as || key;
  const definition = definitions[key] || definitions[kind] || {};
  const blackboard = tileBlackboard(tile,'timeline');
  const high = (tile.heightType === 1 || tile.heightType === 'HIGHLAND') && geometry !== 'tile_flystart';
  const wall = high || ['tile_passable_wall','tile_passable_wall_forbidden'].includes(geometry);
  const allowed = ['MELEE','RANGED','ALL'].includes(tile.buildableType) ||
    (typeof tile.buildableType === 'number' && tile.buildableType > 0);
  const portal = entrances.has(geometry);
  const isHole = holes.has(geometry);
  const box = geometry === 'tile_crate';
  const fence = geometry === 'tile_fence';
  const lift = depth ? portal || box ? 48 : fence ? 12 : isHole ? -18 : wall ? 19.2 : 0 : 0;
  const text = key === 'tile_grvtybtn' ? blackboard.gravity : definition.content;
  const yinYang = key.startsWith('tile_yinyang') ? blackboard.yinYang : null;
  const coordinates = !['tile_hole','tile_empty','tile_deepwater','tile_smog'].includes(key) &&
    (wall || !text);
  const caption = `${key} · (${tile.col}, ${tile.row})${imported?.legend ? ' · ' + imported.legend : ''}${!definitions[key] && !imported ? ' · 专属样式未知' : ''}`;
  return {imported,kind,geometry,wall,allowed,portal,isHole,box,fence,lift,text,yinYang,coordinates,caption,
    effect:definition.effect, depth};
}

export function polygon(ctx, points, fill, stroke, width = 1) {
  ctx.beginPath();
  ctx.moveTo(points[0].x,points[0].y);
  for (const point of points.slice(1)) ctx.lineTo(point.x,point.y);
  ctx.closePath();
  if (fill) { ctx.fillStyle = fill; ctx.fill(); }
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = width; ctx.stroke(); }
}

function tileInk(tile) {
  if (tile.portal) return tile.geometry === 'tile_end' ? ['#359dde','#359dde19'] : ['#e72d50','#e72d5019'];
  if (tile.box) return ['#76838b','#3a3c40'];
  if (tile.fence) return ['#aaa','#737373'];
  if (tile.isHole) return ['#353535','#0b0b0b'];
  if (tile.wall) return ['#424242',tile.allowed ? '#bababa' : '#171717'];
  if (tile.allowed) return ['#858585','#747474'];
  return ['#393939',tile.kind === 'tile_floor' || tile.kind === 'tile_road' ? '#323232' : '#171717'];
}

function drawMotif(ctx, points, center, motif, ink) {
  if (!ink) return;
  ctx.save();
  polygon(ctx,points);
  ctx.clip();
  ctx.strokeStyle = ink;
  ctx.fillStyle = ink;
  ctx.lineWidth = 1.5;
  const {x,y} = center;
  if (motif === 'dots' || motif === 'rings') {
    for (let dy = -32; dy <= 32; dy += 7) for (let dx = -32; dx <= 32; dx += 7)
      ctx.fillRect(x + dx,y + dy,2,2);
  } else {
    ctx.beginPath();
    for (let i = -90; i <= 90; i += 7) {
      if (motif === 'grid' || motif === 'crosshatch') {
        ctx.moveTo(x + i,y - 54); ctx.lineTo(x + i,y + 54);
        ctx.moveTo(x - 54,y + i); ctx.lineTo(x + 54,y + i);
      } else { ctx.moveTo(x + i - 54,y - 54); ctx.lineTo(x + i + 54,y + 54); }
    }
    ctx.stroke();
  }
  ctx.restore();
}

export function drawAtlas(ctx, art, sprite, images, x, y, size, layers) {
  const atlas = art?.visuals?.atlases[sprite?.atlas];
  if (!atlas) return false;
  const image = images.get(resourceUrl({path:atlas.path.slice('resources/'.length)},art.snapshotId),layers);
  if (!image) return false;
  const [sx,sy,w,h] = sprite.rect;
  const ratio = size / Math.max(w,h);
  ctx.drawImage(image,sx,sy,w,h,x-w*ratio/2,y-h*ratio/2,w*ratio,h*ratio);
  return true;
}

function label(ctx, text, center, color, size) {
  ctx.fillStyle = color;
  ctx.font = `600 ${size}px "Microsoft YaHei", sans-serif`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text,center.x,center.y);
}

export function drawTerrain(ctx, cells, art, images, coordinates) {
  for (const cell of cells) {
    const {info,top,ground,center,tile} = cell;
    if (!info) {
      polygon(ctx,top,'#101010','#2a2a2a');
      if (coordinates) label(ctx,cell.coordinate,center,'#686868',10);
      continue;
    }
    const [border,fill] = tileInk(info);
    if (info.lift > 0) {
      const side = info.portal ? fill : info.box ? '#292d33' : info.allowed ? '#777' : '#232323';
      for (const i of [1,2,3]) {
        const j = (i+1)%4;
        polygon(ctx,[ground[i],ground[j],top[j],top[i]],side,info.portal ? border : '#3b3b3b');
      }
    }
    polygon(ctx,top,fill,border,info.fence ? 3 : 1);
    if (info.imported?.tint) {
      ctx.save();
      ctx.globalAlpha = .46;
      polygon(ctx,top,info.imported.tint);
      ctx.restore();
      if (info.imported.motif) drawMotif(ctx,top,center,info.imported.motif,'#ffffff28');
    } else if (info.effect) {
      const ink = effectInk[info.effect] || (info.yinYang?.endsWith('_yin') ? '#9888df' :
        info.yinYang?.endsWith('_yang') ? '#e7bd6e' : null);
      drawMotif(ctx,top,center,'diagonal',ink && ink + '78');
    }
    if (info.allowed && !info.box) polygon(ctx,top,null,'#dedede76');
    const symbol = art?.visuals?.symbols[info.imported?.symbol];
    if (symbol) drawAtlas(ctx,art,symbol,images,center.x,center.y,30*center.scale,1);
    if (info.text) label(ctx,info.text,center,'#dedede',11*center.scale);
    else if (info.effect === 'effect_healing') label(ctx,'+',center,'#58b2ed',23*center.scale);
    else if (tile.tileKey.startsWith('tile_yinyang') && !info.yinYang && tile.tileKey !== 'tile_yinyang_switch')
      label(ctx,'?',center,'#f2d193',14);
    else if (coordinates && info.coordinates) label(ctx,cell.coordinate,center,info.wall ? '#727272' : '#a2a2a2',10*center.scale);
  }
}

const annotationInk = {
  legal:['#6ca46f58','#83b085'], normal:['#e4c27550','#e4c275'],
  skill:['#68aabc66','#84c0cd'], preview:['#efa94d50','#efa94d'],
};

export function drawAnnotations(ctx, cells, annotations) {
  for (const [key,value] of annotations) {
    const cell = cells.get(key);
    if (!cell) continue;
    const [fill,border] = value.kind === 'heat' ?
      [`rgba(180,89,49,${Math.max(0,Math.min(1,Number(value.heat) || 0))})`,null] :
      annotationInk[value.kind] || [];
    polygon(ctx,cell.top,fill,border,2);
    if (value.text) label(ctx,value.text,cell.center,'#faf1dc',15*cell.center.scale);
  }
}

export function drawUnits(ctx, units, images, art) {
  for (const unit of units) {
    const {center:{x,y,scale},size,label:text,kind,icon,sprite,old} = unit;
    ctx.globalAlpha = old ? .6 : 1;
    const image = icon && !sprite ? images.get(icon,4) : null;
    const portrait = sprite || image;
    const color = kind === 'enemy' ? '#c93c52' : '#227ca9';
    ctx.beginPath();
    if (portrait || kind === 'ally') ctx.roundRect(x-size/2,y-size/2,size,size,3);
    else ctx.arc(x,y,size/2,0,Math.PI*2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.strokeStyle = '#fff';
    ctx.lineWidth = portrait ? 1 : 2;
    ctx.stroke();
    if (sprite) drawAtlas(ctx,art,sprite,images,x,y,size*.88,4);
    else if (image) ctx.drawImage(image,x-size*.44,y-size*.44,size*.88,size*.88);
    if (portrait) {
      ctx.fillStyle = '#163447';
      ctx.fillRect(x-size/2,y+size*.28,size,11*scale);
    }
    label(ctx,text,{x,y:portrait ? y+size*.43 : y},'#fff',Math.max(8,10*scale));
  }
  ctx.globalAlpha = 1;
}
