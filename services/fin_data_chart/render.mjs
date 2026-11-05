import * as echarts from 'echarts';
import sharp from 'sharp';
import {parentPort, workerData} from 'node:worker_threads';

export function optionsFrom(body) {
  if (!body || typeof body.options !== 'string' || body.options.length>180000) throw new Error('invalid options');
  if (body.id && !/^nex-(line|bar|line-bar|pie|scatter|candlestick)$/.test(body.id)) throw new Error('unknown component');
  const options=JSON.parse(body.options);
  if (!options || Array.isArray(options) || typeof options!=='object') throw new Error('object options required');
  let nodes=0;
  function inspect(value,depth=0) {
    if (++nodes>50000 || depth>24) throw new Error('options too complex');
    if (typeof value==='number' && !Number.isFinite(value)) throw new Error('nonfinite value');
    if (typeof value==='string' && (value.length>12000 || /(?:https?:|file:|data:|javascript:|image:\/\/|<\s*(?:svg|image|script|foreignObject))/i.test(value))) throw new Error('external resources unsupported');
    if (value && typeof value==='object') for (const [key,item] of Object.entries(value)) {
      if (['__proto__','constructor','prototype','renderItem','image'].includes(key)) throw new Error('unsupported resource or executable option');
      inspect(item,depth+1);
    }
  }
  inspect(options);
  options.animation=false;
  return options;
}

export async function render(body) {
  const options=optionsFrom(body);
  const chart=echarts.init(null,null,{renderer:'svg',ssr:true,width:1200,height:700});
  try {
    chart.setOption(options);
    const svg=chart.renderToSVGString();
    if (svg.length>4000000) throw new Error('chart too large');
    const png=await sharp(Buffer.from(svg),{limitInputPixels:1000000}).png().toBuffer();
    if (png.length>2000000) throw new Error('chart too large');
    return png.toString('base64');
  } finally { chart.dispose(); }
}

if (parentPort) render(workerData).then(data=>parentPort.postMessage({data})).catch(()=>parentPort.postMessage({error:'invalid_chart'}));
