import test from 'node:test';
import assert from 'node:assert/strict';
import {createArchiveOperationSource, readShopIdentities, exportArchiveBlob, downloadArchive}
  from '../../src/renderer/features/garrison/archiveQueries.mjs';

const session = 'a'.repeat(32);
const report = {captureSessionId:session, rounds:{3:{}}, players:{1:'one'}, capture:{self:1},
  shopHistoryRef:{schema:2,token:'sqlite1-'+session+'-2'}};

test('browser archive download uses the controlled route without creating a history blob',async()=>{
  const anchor={click(){this.clicked=true;},remove(){this.removed=true;}};
  const doc={createElement(name){assert.equal(name,'a');return anchor;},body:{append(value){assert.equal(value,anchor);}}};
  await downloadArchive(doc,report);
  assert.equal(anchor.href,'/api/garrison/export/'+session+'?version='+report.shopHistoryRef.token);
  assert.equal(anchor.download,'微风的工具包-卫戍战报.json');
  assert.ok(anchor.clicked && anchor.removed);
  await assert.rejects(downloadArchive(doc,{captureSessionId:'../no'}));
});

test('desktop archive does not offer a browser download and shows the structured error',async()=>{
  let response = {ok:true};
  const doc = {defaultView:{breezeDesktop:{async exportGarrisonArchive(path) {
    assert.equal(path,'/api/garrison/export/'+session+'?version='+report.shopHistoryRef.token);
    return response;
  }}}};
  assert.equal(await downloadArchive(doc,report),true);
  response = {ok:true,cancelled:true};
  assert.equal(await downloadArchive(doc,report),false);
  response = {ok:false,code:'UI.REQUEST_REJECTED',error:'卫戍归档已变化，请重新打开战报。'};
  await assert.rejects(downloadArchive(doc,report),{code:response.code,message:response.error});
});

test('legacy operation source requests one round page and retains a consistent token', async () => {
  const calls = [];
  const source = createArchiveOperationSource(report, async url => {
    calls.push(url);
    return {schema:1,total:5000,rows:[{round:3,type:'付费刷新'}],token:report.shopHistoryRef.token};
  });
  const page = await source.loadPage(3,0,25);
  assert.equal(page.total,5000);
  assert.equal(calls.length,1);
  assert.match(calls[0], /operations\//);
  assert.match(calls[0], /round=3/);
  assert.match(calls[0], /limit=25/);
});

test('Boss identities use their dedicated projection and never request full shop history', async () => {
  let route;
  const rows = await readShopIdentities(report,3, async url => {
    route=url;return {schema:1,rows:[{round:3,seat:1,hand:{items:[]}}]};
  });
  assert.match(route, /shop-identities\//);
  assert.equal(rows.length,1);
  assert.equal(report.shopHistory,undefined);
});

test('local export consumes a bounded stream without parsing the history JSON', async () => {
  let called;
  const blob = await exportArchiveBlob(report,true, async url => {
    called=url;
    return new Response('{"shopArchiveVersion":1,"rows":[]}',{headers:{'Content-Type':'application/json'}});
  });
  assert.match(called, /export\//);
  assert.match(await blob.text(), /shopArchiveVersion/);
});
