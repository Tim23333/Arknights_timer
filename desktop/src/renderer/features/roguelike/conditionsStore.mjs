import {cleanConditions} from './conditionsModel.mjs';
import {workspaceRequest} from '../../shared/api/workspaceStorage.mjs';
import {preference} from '../../shared/api/diagnostics.mjs';

const legacyPrefix = 'breeze.roguelike.conditions.v1.';

function contentOf(record) {
  const nodes = Object.entries(record?.nodes ?? {}).sort(([left],[right]) => left.localeCompare(right));
  return JSON.stringify({run:cleanConditions(record).run,nodes:nodes.flatMap(([key,value]) => {
    const {node} = cleanConditions({node:value});
    return Object.keys(node).length ? [[key,node]] : [];
  })});
}

export function createRunConditionStore({storage,request = workspaceRequest}) {
  let localRunId, localRun;
  const localNodes = new Map();

  function selectRun(scope) {
    if (scope.runId === localRunId) return;
    localRunId = scope.runId;
    localRun = null;
    localNodes.clear();
  }

  function send(op, scope, data, signal, revision) {
    const {topic,storageId,runId,generation,sessionId,editMode,variant} = scope;
    const identity = {topic,storageId,runId,generation,sessionId};
    if (op === 'write' && editMode) {
      identity.editMode = editMode;
      if (editMode === 'node') identity.nodeVariant = variant;
    }
    return request('roguelike',op,data,{scope:identity,revision,signal,eventScope:'roguelike'});
  }

  function legacySnapshot(scope) {
    const old = storage();
    const key = `${legacyPrefix}${scope.topic}.${scope.storageId}`;
    const raw = old.getItem(key);
    if (raw === null) return null;
    const record = JSON.parse(raw);
    if (record?.version !== 1) throw new Error('旧版肉鸽条件格式不可用');
    return {record,clear() {
      if (old.getItem(key) === raw) old.removeItem(key);
    }};
  }

  function project(scope, response) {
    const record = response?.data;
    const durable = Boolean(response && !scope.ambiguous && !record?.ambiguous);
    const run = durable ? record?.run : localRun;
    const node = durable && scope.nodeKey ? record?.nodes?.[scope.nodeKey] : localNodes.get(scope.nodeSlot);
    return {settings:cleanConditions({run,node}),durable,revision:response?.revision};
  }

  return {
    async readPreview(scope, signal) {
      signal?.throwIfAborted();
      const local = scope.runId === localRunId ? localRun : undefined;
      const response = scope.storageId && !scope.ambiguous ? await send('read',scope,undefined,signal) : null;
      const record = response && !response.data?.ambiguous ? response.data : null;
      const nodes = response && !response.data?.ambiguous ? record?.nodes
        : scope.runId === localRunId ? Object.fromEntries(localNodes) : undefined;
      return {run:cleanConditions({run:response && !response.data?.ambiguous ? record?.run : local}).run,nodes};
    },
    async verify(scope, signal) {
      return send('verify',scope,undefined,signal);
    },
    async read(scope, signal) {
      signal?.throwIfAborted();
      selectRun(scope);
      if (!scope.storageId || scope.ambiguous) return project(scope);
      let response = await send('read',scope,undefined,signal);
      if (!response.data?.ambiguous) {
        const legacy = preference(() => legacySnapshot(scope),null);
        if (legacy) {
          response = await send('migrate',scope,legacy.record,signal);
          signal?.throwIfAborted();
          if (response.data && !response.data.ambiguous &&
              contentOf(legacy.record) === contentOf(response.data) &&
              (!legacy.record.runUid || legacy.record.runUid === response.data.runUid)) {
            preference(legacy.clear,undefined);
          }
        }
      }
      return project(scope,response);
    },
    async write(scope, value, previous, signal) {
      signal?.throwIfAborted();
      const settings = cleanConditions(value);
      selectRun(scope);
      if (!previous.durable) {
        localRun = settings.run;
        if (scope.nodeSlot) localNodes.set(scope.nodeSlot,settings.node);
        return project(scope);
      }
      const response = await send('write',scope,{...settings,nodeKey:scope.nodeKey},signal,previous.revision);
      signal?.throwIfAborted();
      if (!scope.nodeKey && scope.nodeSlot && localRunId === scope.runId) localNodes.set(scope.nodeSlot,settings.node);
      return project(scope,response);
    },
  };
}
