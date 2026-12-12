export const GARRISON_SCENE_NOTICE_KEY = 'garrison-pc-scene';

export function isDetailReadNotice(item) {
  // Older backends may still send queued detail failures during a renderer refresh.
  return item.code === 'CAPTURE.DETAIL_READ_FAILED' || item.key === 'garrison-pc-scene-detail';
}
