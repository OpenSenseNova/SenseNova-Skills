import path from 'node:path';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {ROOT} from './core.mjs';
const execute=promisify(execFile);

export async function vectorAsset(operation,source,frame,{python=process.env.TEXT_PYTHON??'python3',output,response,request,prefix}={}) {
  const args=[path.join(ROOT,'src/vector_asset.py'),operation,source,String(frame.width),String(frame.height)];
  for(const [key,value] of Object.entries({output,response,request,prefix}))if(value)args.push('--'+key,value);
  const {stdout}=await execute(python,args,{timeout:300000,maxBuffer:2*1024*1024});
  return operation==='embed'?stdout.trim():JSON.parse(stdout);
}

export async function renderVector(source,output) {
  await execute(process.execPath,[path.join(ROOT,'src/vector-render.mjs'),source,output],{timeout:300000,maxBuffer:1024*1024});
}
