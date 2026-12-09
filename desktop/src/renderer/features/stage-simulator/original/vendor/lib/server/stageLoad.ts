import { enemyDatabase } from '$lib/assetTables.mjs';
import { overwriteBlackboard } from '$lib/functions/skillHelpers';
import { sortEnemies } from '$lib/functions/enemyHelpers';
import { parseTraps } from '$lib/functions/trapHelpers';
import type { Enemy, Language, MapConfig } from '$lib/types';

type MutableEnemyStats = Record<string, unknown> & {
	traits: Enemy['traits'];
};

type StageEnemyConfig = {
	id: string;
	prefabKey: string;
	level: number;
	overwrittenData?: Record<string, unknown>;
};

export const prepareStage = (mapConfig: MapConfig, language: Language, templates = enemyDatabase as Record<string, Enemy>) => {
	const enemies = (mapConfig.enemies as unknown as StageEnemyConfig[]).map(
		({ id, prefabKey, level, overwrittenData }) => {
			const template = templates[prefabKey];
			if (!template || !template.stats[level]) throw new Error(`关卡敌人资料不完整：${prefabKey} / ${level}`);
			const enemy = structuredClone(template);
			const stats = structuredClone(enemy.stats[level]) as unknown as MutableEnemyStats;

			enemy.stageId = id;
			enemy.level = level;
			Object.assign(enemy, { stats });
			if (overwrittenData) {
				enemy.overwritten = true;
				for (const key in overwrittenData) {
					if (key === 'talentBlackboard') {
						overwriteBlackboard(stats, overwrittenData[key]);
					} else if (key === 'levelType') {
						if (overwrittenData[key] === 'NORMAL') {
							enemy.type = enemy.type.filter((type) => !['BOSS', 'ELITE'].includes(type));
						}
					} else {
						stats[key] = overwrittenData[key];
					}
				}
			}
			enemy.traits = stats.traits;
			return enemy;
		}
	);

	const weights: Record<string, number> = {};
	for (const [index, enemy] of enemies.entries()) {
		if (weights[enemy.id] === undefined) {
			weights[enemy.id] = index;
		}
	}
	enemies.sort((a: Enemy, b: Enemy) => weights[a.id] - weights[b.id]);
	if (
		!mapConfig.id.includes('duel') &&
		!mapConfig.id.includes('_t_') &&
		!mapConfig.id.includes('_ev_')
	) {
		enemies.sort(sortEnemies);
	}

	const traps = parseTraps(mapConfig.traps, language);
	return { mapConfig, enemies, traps };
};

