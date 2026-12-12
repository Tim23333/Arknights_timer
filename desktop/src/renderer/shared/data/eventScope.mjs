export const EVENT_SCOPE = Object.freeze({
  GLOBAL:'global', OVERVIEW:'overview', GARRISON:'garrison', ROGUELIKE:'roguelike',
});
export const EVENT_SCOPE_LABELS = Object.freeze({global:'全局', overview:'通用', garrison:'卫戍', roguelike:'肉鸽'});
export const validEventScope = scope => typeof scope === 'string' && Object.hasOwn(EVENT_SCOPE_LABELS, scope);
