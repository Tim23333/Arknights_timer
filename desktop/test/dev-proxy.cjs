const assert = require('node:assert/strict');
const {test} = require('node:test');
const {mkdir} = require('node:fs/promises');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const http = require('node:http');
const net = require('node:net');
const {fixture} = require('./harness.cjs');

const repository = path.resolve(__dirname,'../..');
const helper = pathToFileURL(path.join(repository,'desktop/scripts/dev-proxy.mjs')).href;

test('development backend override accepts only an explicit HTTP 127.0.0.1 origin', async () => {
  const {devBackendOrigin} = await import(helper);
  assert.equal(devBackendOrigin(undefined),'http://127.0.0.1:8774');
  assert.equal(devBackendOrigin('http://127.0.0.1:80'),'http://127.0.0.1:80');
  assert.equal(devBackendOrigin('http://127.0.0.1:45678/'),'http://127.0.0.1:45678');
  for (const invalid of ['', 'http://localhost:8774','http://127.1:8774','https://127.0.0.1:8774',
    'http://127.0.0.1','http://127.0.0.1:0','http://127.0.0.1:99999','http://127.0.0.1:8774/path',
    'http://user:pass@127.0.0.1:8774','http://127.0.0.1:8774?x=1','http://192.168.1.1:8774']) {
    assert.throws(() => devBackendOrigin(invalid), invalid);
  }
});

test('real Vite proxy forwards same-origin POST and retains backend rejection of foreign origins and hosts', {timeout:20000}, async () => {
  await import(helper);
  const temporary = path.join(repository,'.cache','dev-proxy-test');
  await mkdir(temporary,{recursive:true});
  process.env.TEMP = process.env.TMP = process.env.TMPDIR = temporary;
  const service = await fixture();
  const previous = process.env.BREEZE_DEV_BACKEND;
  process.env.BREEZE_DEV_BACKEND = new URL(service.url).origin;
  let dev;
  try {
    const port = await new Promise((resolve,reject) => {
      const probe = net.createServer();
      probe.once('error',reject);
      probe.listen(0,'127.0.0.1',() => { const selected = probe.address().port; probe.close(() => resolve(selected)); });
    });
    const {createServer} = await import('vite');
    dev = await createServer({configFile:path.join(repository,'desktop/vite.config.mjs'),
      optimizeDeps:{noDiscovery:true,include:[]}, server:{port,strictPort:true}});
    await dev.listen();
    const origin = 'http://127.0.0.1:' + dev.httpServer.address().port;
    const post = headers => new Promise((resolve,reject) => {
      const body = JSON.stringify({action:'proxy-test',params:{}});
      const request = http.request(origin+'/api/command',{method:'POST',
        headers:{'Content-Type':'application/json','Content-Length':Buffer.byteLength(body),...headers}},response => {
        let raw = '';
        response.setEncoding('utf8');
        response.on('data',chunk => { raw += chunk; });
        response.on('end',() => resolve({status:response.statusCode,json:async () => JSON.parse(raw)}));
      });
      request.once('error',reject);
      request.setTimeout(5000,() => request.destroy(new Error('Proxy test request timed out')));
      request.end(body);
    });
    const accepted = await post({Origin:origin,'Sec-Fetch-Site':'same-origin'});
    assert.equal(accepted.status,200);
    assert.equal((await accepted.json()).accepted,true);
    assert.equal((await fetch(origin+'/api/health')).status,200);
    for (const route of ['/resources/catalog.json','/plugins/breeze/resources/breeze.png']) {
      const asset = await fetch(origin+route,{headers:{Origin:origin}});
      assert.equal(asset.status,200,route);
      assert.ok((await asset.arrayBuffer()).byteLength > 0);
      assert.equal((await fetch(origin+route,{headers:{Origin:'https://foreign.example'}})).status,403,route);
    }
    for (const headers of [
      {Origin:'https://foreign.example'},
      {Origin:'http://127.0.0.1:1'},
      {Origin:'null'},
      {Origin:origin,Host:new URL(service.url).host},
      {Host:new URL(service.url).host},
      {Origin:origin,'Sec-Fetch-Site':'cross-site'},
    ]) {
      const response = await post(headers);
      assert.equal(response.status,403,JSON.stringify(headers));
      assert.equal((await response.json()).code,'UI.REQUEST_REJECTED');
    }
  } finally {
    if (previous === undefined) delete process.env.BREEZE_DEV_BACKEND;
    else process.env.BREEZE_DEV_BACKEND = previous;
    await dev?.close();
    await service.close();
  }
});
