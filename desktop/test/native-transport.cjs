const {test}=require('node:test');
const assert=require('node:assert/strict');
const {Writable}=require('node:stream');
const {createMiniEventParser,createLatestMiniWriter}=require('../dist/main/miniTransport.js');
const packet=generation=>JSON.stringify({event:'mini-input',payload:{kind:'wheel',x:1,y:2,delta:120,hwnd:'0x1234',generation}})+'\n';

test('native event framing parses a large chunk of complete records before bounding its incomplete remainder',()=>{
  const seen=[],errors=[];
  const parser=createMiniEventParser(value=>seen.push(value),error=>errors.push(error));
  parser.push(Array.from({length:1000},(_,index)=>packet(index)).join(''));
  assert.equal(seen.length,1000);assert.equal(errors.length,0);
  parser.push('x'.repeat(70000));assert.equal(errors.length,1);
  parser.push('discarded remainder\n'+packet(1001));
  assert.equal(seen.at(-1).generation,1001);assert.equal(errors.length,1);
  parser.close();parser.push(packet(1002));assert.equal(seen.at(-1).generation,1001);
});

test('blocked native stdin retains only the latest configuration and releases its drain listener',async()=>{
  const chunks=[],callbacks=[],errors=[];
  const stream=new Writable({highWaterMark:1,write(chunk,encoding,callback){chunks.push(chunk.toString());callbacks.push(callback);}});
  const writer=createLatestMiniWriter(stream,error=>errors.push(error));
  for(let generation=0;generation<1000;generation++)writer.send({generation});
  assert.equal(chunks.length,1);
  callbacks.shift()();await new Promise(setImmediate);
  assert.equal(chunks.length,2);
  assert.equal(JSON.parse(chunks[1]).params.generation,999);
  writer.close();writer.send({generation:1000});
  callbacks.shift()();await new Promise(setImmediate);
  assert.equal(chunks.length,2);assert.equal(stream.listenerCount('drain'),0);assert.equal(errors.length,0);
  stream.end();
});
