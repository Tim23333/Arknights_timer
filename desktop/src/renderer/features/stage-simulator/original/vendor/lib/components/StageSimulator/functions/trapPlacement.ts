import type {Position} from '$lib/types';

type Candidate = {pos: Position; blackboard?: unknown[]};
type RandomTileRules = Record<string, string[]> & {tiles?: Record<string, Candidate[]>};

export function resolveTrapPlacement(
  rules: RandomTileRules | undefined, key: string, actionKey: string | null,
  random: () => number, isOccupied: (position: Position) => boolean
) {
  const tileIds = rules?.[actionKey ?? key] ?? rules?.[key];
  if (!Array.isArray(tileIds) || !tileIds.length) return null;
  const id = tileIds[Math.floor(random() * tileIds.length)];
  const tiles = rules?.tiles?.[id];
  if (!tiles) return null;
  const available = tiles.filter(tile => !isOccupied(tile.pos));
  return available[Math.floor(random() * available.length)] ?? null;
}
