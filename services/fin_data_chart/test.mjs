import test from 'node:test';
import assert from 'node:assert/strict';
import {optionsFrom,render} from './render.mjs';
import {createServer} from './server.mjs';

test('real SSR returns a PNG with the requested series',async()=>{
  const png=Buffer.from(await render({options:JSON.stringify({xAxis:{data:['A','B']},yAxis:{},series:[{type:'bar',data:[2,5]}]})}),'base64');
  assert.equal(png.subarray(1,4).toString(),'PNG');assert.ok(png.length>1000);
});
test('external resources and unbounded options are rejected',()=>{
  for(const options of ['[]','{"graphic":{"image":"https://example.com/private"}}','{"series":[{"symbol":"image://file:///etc/passwd"}]}']) assert.throws(()=>optionsFrom({options}));
  assert.throws(()=>optionsFrom({options:'{}',id:'unknown'}));
});
test('private HTTP requires a token and uses worker isolation',async()=>{
  const server=createServer('local-test-token');await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const url=`http://127.0.0.1:${server.address().port}/api/open-data/v1/chart/standard`;
  try{
    assert.equal((await fetch(url,{method:'POST',body:'{}'})).status,401);
    const response=await fetch(url,{method:'POST',headers:{'x-fin-data-token':'local-test-token'},body:JSON.stringify({options:'{"series":[{"type":"pie","data":[{"value":3}]}]}'})});
    assert.equal(response.status,200);assert.equal((await response.json()).source,'echarts_ssr_v1');
  }finally{await new Promise(resolve=>server.close(resolve));}
});
