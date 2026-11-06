import http from 'node:http';
import {timingSafeEqual} from 'node:crypto';
import {Worker} from 'node:worker_threads';
import {pathToFileURL} from 'node:url';

export function createServer(token=process.env.CHART_SERVICE_TOKEN) {
  let inflight=0;
  return http.createServer(async(req,res)=>{
    const reply=(status,value)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'});res.end(JSON.stringify(value));};
    if (req.method==='GET' && req.url==='/health') return reply(200,{status:'ok'});
    const provided=String(req.headers['x-fin-data-token']||'');
    if (!token || Buffer.byteLength(provided)!==Buffer.byteLength(token) || !timingSafeEqual(Buffer.from(provided),Buffer.from(token))) return reply(401,{error:'unauthorized'});
    if (req.method==='GET' && req.url==='/ready') return reply(200,{service:'fin-data-chart',status:'ready',capacity:2,inflight});
    if (req.method!=='POST' || !['/api/open-data/v1/chart/standard','/api/open-data/v1/chart/component'].includes(req.url)) return reply(404,{error:'not_found'});
    if (inflight>=2) return reply(503,{error:'render_busy'});
    inflight++;
    let worker;
    try {
      let length=0; const chunks=[];
      for await (const part of req) {length+=part.length;if(length>400000){reply(413,{error:'body_too_large'});return;}chunks.push(part);}
      const body=JSON.parse(Buffer.concat(chunks).toString('utf8'));
      const keys=Object.keys(body).sort().join(',');
      if (keys!==(req.url.endsWith('component')?'id,options':'options') || (req.url.endsWith('component') && typeof body.id!=='string')) throw new Error('invalid request');
      worker=new Worker(new URL('./render.mjs',import.meta.url),{workerData:body,resourceLimits:{maxOldGenerationSizeMb:128,maxYoungGenerationSizeMb:32}});
      const output=await new Promise((resolve,reject)=>{
        const timer=setTimeout(()=>reject(new Error('render timeout')),5000);
        worker.once('message',value=>{clearTimeout(timer);resolve(value);});
        worker.once('error',error=>{clearTimeout(timer);reject(error);});
        worker.once('exit',code=>{if(code!==0){clearTimeout(timer);reject(new Error('worker terminated'));}});
      });
      if (output.error) return reply(400,{error:output.error});
      return reply(200,{source:'echarts_ssr_v1',code:0,message:'ok',data:output.data});
    } catch {return reply(400,{error:'invalid_chart'});}
    finally {if(worker) await worker.terminate();inflight--;}
  });
}
if (process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href) createServer().listen(Number(process.env.PORT||8021),process.env.HOST||'127.0.0.1');
