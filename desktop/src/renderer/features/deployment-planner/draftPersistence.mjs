import {sameWorkspaceValue} from '../../shared/data/workspacePersistence.mjs';

const records = value => value && typeof value === 'object' && !Array.isArray(value) ? value : {};
const fields = ['plans','planSnapshots','versionedPlans','squadsBySnapshot'];

export function mergeDraftDocuments(earlier, later) {
  const combined = {version:1,squad:records(later?.squad ?? earlier?.squad),...Object.fromEntries(fields.map(field =>
    [field,{...records(earlier?.[field]),...records(later?.[field])}]))};
  for (const key of Object.keys(records(later?.plans))) {
    if (!Object.hasOwn(records(later?.planSnapshots),key)) delete combined.planSnapshots[key];
  }
  return combined;
}

export function includesLegacyDrafts(legacy, durable) {
  return durable?.version === 1 && fields.every(field => Object.entries(records(legacy[field])).every(([key,value]) =>
    Object.hasOwn(records(durable[field]),key) && sameWorkspaceValue(value,durable[field][key]))) &&
    (!Object.hasOwn(legacy,'squad') || sameWorkspaceValue(legacy.squad,durable.squad));
}

export function applyDraftWrite(document, change) {
  const {key,plan,snapshotId,squad,squadSnapshotId,updateLegacySquad} = change;
  const draft = mergeDraftDocuments(document);
  if (key !== null) {
    draft.plans[key] = plan;
    if (snapshotId) {
      draft.planSnapshots[key] = snapshotId;
      draft.versionedPlans[snapshotId + '/' + key] = plan;
    } else delete draft.planSnapshots[key];
  }
  if (squadSnapshotId) draft.squadsBySnapshot[squadSnapshotId] = squad;
  if (updateLegacySquad) draft.squad = squad;
  return draft;
}

export function draftWriteKey(change) {
  return JSON.stringify([change.key,change.snapshotId,change.squadSnapshotId,change.updateLegacySquad]);
}

export function draftAffectedKeys({key,squadSnapshotId,updateLegacySquad}) {
  return [...(key === null ? [] : ['plan:' + key]),...(squadSnapshotId ? ['squad:' + squadSnapshotId] : []),
    ...(updateLegacySquad ? ['default-squad'] : [])];
}

export function draftWriteTarget(document, change) {
  const {key,snapshotId,squadSnapshotId,updateLegacySquad} = change;
  return [key === null ? null : document?.plans?.[key], key === null ? null : document?.planSnapshots?.[key],
    key !== null && snapshotId ? document?.versionedPlans?.[snapshotId + '/' + key] : null,
    squadSnapshotId ? document?.squadsBySnapshot?.[squadSnapshotId] : null,
    updateLegacySquad ? document?.squad : null];
}
