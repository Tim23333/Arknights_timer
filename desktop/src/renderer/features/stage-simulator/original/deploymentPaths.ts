import {SPFA} from './vendor/lib/components/StageSimulator/objects/SPFA';
import type {Position} from './vendor/lib/types';
import {buildRouteGeometry, routeMotion, routePoints} from '../../../shared/map/routeGeometry.mjs';

type Tile = Position & {passableMask?: string | number};
type Offset = {x?: number; y?: number};
type Route = {
  motionMode?: string | number;
  allowDiagonalMove?: boolean;
  startPosition: Position;
  endPosition: Position;
  spawnOffset?: Offset;
  checkpoints?: {type: string | number; time?: number; position?: Position; reachOffset?: Offset}[];
};
const isWalkable = (tile: Tile) => ['ALL','WALK_ONLY',0,2].includes(tile.passableMask ?? '');

export function deploymentPaths(board: {rows: number; cols: number; tiles: Tile[]},
  routes: (Route | null)[] = [], extra: (Route | null)[] = []) {
  const layout = Array.from({length:board.rows}, () => Array<number>(board.cols).fill(Infinity));
  for (const tile of board.tiles) if (isWalkable(tile)) layout[tile.row][tile.col] = 0;
  const finder = new SPFA(layout);
  const valid = (point: Position | undefined): point is Position => !!point &&
    Number.isFinite(point.row) && Number.isFinite(point.col);
  const parse = (route: Route | null, index: number, prefix: string) => {
    if (!route || !valid(route.startPosition) || !valid(route.endPosition)) return [];
    if (['E_NUM','2',2].includes(route.motionMode ?? '')) return [];
    const motion = routeMotion(route.motionMode);
    const diagonal = route.allowDiagonalMove ?? true;
    const sameCell = ([col,row]: [number,number], point:Position) => col === point.col && row === point.row;
    function solve(from: Position, to: Position) {
      if (motion === 'air' || from.col === to.col && from.row === to.row) return [];
      const path = finder.findPath(from,to,diagonal,true);
      if (!path.length) return null;
      const first = sameCell(path[0],from) ? 1 : 0;
      const last = sameCell(path[path.length-1],to) ? path.length-1 : path.length;
      return path.slice(first,last).map(([col,row]) => ({col,row}));
    }
    const points = routePoints(route);
    const geometry = buildRouteGeometry(points,solve);
    const segments = geometry.legs.filter(leg => !leg.fallback).map(leg => [leg.from,leg.to]);
    const unresolved = geometry.legs.some(leg => leg.fallback);
    return [{id:`${prefix}:${index}`,points,geometry,segments,motion,unresolved,
      label:`${prefix === 'extra' ? '额外' : ''}路线 ${index + 1}`}];
  };
  return [...routes.flatMap((route,index) => parse(route,index,'normal')),
    ...extra.flatMap((route,index) => parse(route,index,'extra'))];
}
