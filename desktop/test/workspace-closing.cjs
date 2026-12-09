const assert = require('node:assert/strict');
const {test} = require('node:test');
const {EventEmitter} = require('node:events');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {transpileModule,ModuleKind,ScriptTarget} = require('typescript');

const source = readFileSync(path.join(__dirname,'../src/main/workspaceClosing.ts'),'utf8');
const {outputText} = transpileModule(source,{compilerOptions:{module:ModuleKind.CommonJS,target:ScriptTarget.ES2022}});
const exportsForTest = {};
class Port extends EventEmitter {
  start() {}
  close() {this.closed = true;}
}
class Channel {
  constructor() {this.port1 = new Port();this.port2 = this.port1;}
}
new Function('require','exports',outputText)(name => {
  assert.equal(name,'electron');
  return {MessageChannelMain:Channel};
},exportsForTest);

test('workbench close waits for an acknowledgement and shares it with app quit', async () => {
  const origin = 'http://127.0.0.1:8774', reports = [];
  const window = new EventEmitter();
  let closed = false, requested = 0, port;
  window.isDestroyed = () => closed;
  window.close = () => {
    let stopped = false;
    window.emit('close',{preventDefault() {stopped = true;}});
    if (!stopped) {closed = true;window.emit('closed');}
  };
  window.webContents = {
    getURL:() => origin + '/?view=roguelike',
    postMessage(channel,_data,[send]) {assert.equal(channel,'breeze:workspace-close');requested++;port = send;},
  };
  const prepare = exportsForTest.installWorkspaceClosing(window,origin,error => reports.push(error.message));
  window.close();
  const pending = prepare();
  assert.equal(requested,1);
  assert.equal(closed,false);
  port.emit('message',{data:{saved:false,recoverable:false}});
  assert.equal(await pending,false);
  assert.equal(closed,false);
  assert.equal(port.closed,true);
  assert.equal(reports.length,1);
  window.close();
  const recovered = prepare();
  port.emit('message',{data:{saved:false,recoverable:true}});
  assert.equal(await recovered,true);
  assert.equal(closed,true);
  assert.equal(requested,2);
  assert.equal(reports.length,2);
});
