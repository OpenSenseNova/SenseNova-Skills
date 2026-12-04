const registered=new Map();

export function loadFonts(fonts,characters=''){
  const unicodeRange=Array.from(characters,char=>'U+'+char.codePointAt(0).toString(16)).join(',');
  return Promise.all(fonts.map(font=>{
    const key=JSON.stringify([font.alias,font.sha256,font.style,font.previewUrl]);
    if(!registered.has(key)){
      const descriptor={weight:'100 900',style:font.style};
      const full=new FontFace(font.alias,'url("'+font.url+'")',descriptor);
      let first=full;
      if(font.previewUrl&&unicodeRange){
        first=new FontFace(font.alias,'url("'+font.previewUrl+'")',{...descriptor,unicodeRange});
      }
      const preview=first;
      const loading=first.load().then(loaded=>{
        if(loaded!==full)document.fonts.add(full);
        document.fonts.add(loaded);
        if(loaded!==full){
          // 有新字时浏览器请求完整字体，再用完整字体统一整段整形。
          full.loaded.then(()=>document.fonts.delete(preview)).catch(()=>{});
        }
      }).catch(error=>{
        registered.delete(key);document.fonts.delete(full);throw error;
      });
      registered.set(key,loading);
    }
    return registered.get(key);
  }));
}
