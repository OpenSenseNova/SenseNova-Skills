// 在规划给定的小窗口内找完整的笔画内部块，用重叠区的颜色误差拼成可重复的墨纹。
export function inkTile(rgba,width,height,color,{adaptive=false}={}){
  const rgb=[1,3,5].map(i=>parseInt(color.slice(i,i+2),16));
  const extent=96;
  let side=9,valid=[],independent=0;
  const integral=new Uint32Array((width+1)*(height+1)),stride=width+1;
  for(let y=0;y<height;y++){
    let sum=0;
    for(let x=0;x<width;x++){
      const pix=(y*width+x)*4,i=(y+1)*stride+x+1;
      sum+=Number(rgba[pix+3]<250||rgb.some((c,j)=>Math.abs(rgba[pix+j]-c)>48));
      integral[i]=integral[i-stride]+sum;
    }
  }
  // 新取样优先保留大块细节；小块至少来自两个不重叠位置，避免把一个像素邻域无限复用。
  for(const candidateSide of adaptive?[9,7,5]:[9]){
    side=candidateSide;valid=[];
    for(let y=0;y<=height-side;y++)for(let x=0;x<=width-side;x++){
      const a=y*stride+x,b=a+side*stride;
      if(!(integral[b+side]-integral[b]-integral[a+side]+integral[a]))valid.push((y*width+x)*4);
    }
    const origins=[];
    for(const offset of valid){
      const pixel=offset/4,x=pixel%width,y=Math.floor(pixel/width);
      if(origins.every(([ox,oy])=>Math.abs(x-ox)>=side||Math.abs(y-oy)>=side))origins.push([x,y]);
      if(origins.length===2)break;
    }
    independent=origins.length;
    if(!adaptive||valid.length>=4&&independent>=2)break;
  }
  if(!valid.length||adaptive&&(valid.length<4||independent<2))
    throw Error('Ink sample has insufficient interior patches matching base_color; select a larger target interior region or adjust base_color');
  const step=side-Math.ceil(side/3);
  let seed=3808;
  const pick=()=>valid[(seed=(Math.imul(seed,1664525)+1013904223)>>>0)%valid.length];
  const canvas=Buffer.alloc(extent*extent*4);
  for(let y=0;y<extent;y+=step)for(let x=0;x<extent;x+=step){
    const h=Math.min(side,extent-y),w=Math.min(side,extent-x);
    let best=Infinity,origin=0;
    for(let n=0;n<16;n++){
      const offset=pick();let error=0;
      for(let j=0;j<h;j++)for(let i=0;i<w;i++){
        const dst=((y+j)*extent+x+i)*4,src=offset+(j*width+i)*4;
        if(canvas[dst+3])for(let k=0;k<3;k++)error+=(rgba[src+k]-canvas[dst+k])**2;
      }
      if(error<best){best=error;origin=offset;}
    }
    for(let j=0;j<h;j++)for(let i=0;i<w;i++){
      const dst=((y+j)*extent+x+i)*4,src=origin+(j*width+i)*4;
      const weight=canvas[dst+3]?Math.min(x?(i+1)/(side-step+1):1,y?(j+1)/(side-step+1):1,1):1;
      for(let k=0;k<3;k++)canvas[dst+k]=Math.round(canvas[dst+k]*(1-weight)+rgba[src+k]*weight);
      canvas[dst+3]=255;
    }
  }
  return {data:canvas,size:extent,sampling:{version:adaptive?2:1,patch_size:side,candidates:valid.length,independent_patches:independent}};
}
