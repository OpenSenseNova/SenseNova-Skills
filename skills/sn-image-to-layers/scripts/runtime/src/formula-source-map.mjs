import TexParserModule from 'mathjax-full/js/input/tex/TexParser.js';
import {SVGWrapper} from 'mathjax-full/js/output/svg/Wrapper.js';

const TexParser=TexParserModule.default??TexParserModule;

// MathJax 同步编译期间记录解析器的真实源码范围，不插入 TeX 分组或颜色命令。
// 子解析器通过 GetArgument 的消费位置定位；宏改写源码时保留外层调用范围。
export function withFormulaSourceMap(tex,source,compile) {
  const prototype=TexParser.prototype,parse=prototype.Parse,argument=prototype.GetArgument,brackets=prototype.GetBrackets;
  const svgNode=SVGWrapper.prototype.standardSVGnode;
  const factory=tex.parseOptions.nodeFactory,create=factory.create;
  const contexts=new WeakMap(),pending=[],frames=[],sourceMap=[];
  const codepoint=offset=>Array.from(source.slice(0,offset)).length;
  SVGWrapper.prototype.standardSVGnode=function(parent){
    const node=svgNode.call(this,parent),box=this.getBBox();
    this.adaptor.setAttribute(node,'data-layout-bounds',[0,-box.d*1000,(box.w+(box.ic??0))*1000,box.h*1000].join(' '));
    return node;
  };
  const capture=method=>function(...args){
    const before=this.i,value=method.apply(this,args),context=contexts.get(this);
    if(context&&this.string===context.text&&typeof value==='string'){
      let start=before;
      while(/\s/.test(this.string[start]??'')&&start<this.string.length)start++;
      if(this.string[start]==='{'||this.string[start]==='[')start++;
      if(this.string.slice(start,start+value.length)===value)
        pending.push({owner:this,value,offset:context.positions[start],positions:context.positions.slice(start,start+value.length+1)});
    }
    return value;
  };
  prototype.GetArgument=capture(argument);
  prototype.GetBrackets=capture(brackets);
  prototype.Parse=function(){
    const owner=frames.at(-1)?.parser;
    const index=pending.findIndex(item=>item.owner===owner&&item.value===this.string);
    const located=index>=0?pending.splice(index,1)[0]:null;
    const context=located?{text:this.string,offset:located.offset,positions:located.positions}:!owner&&this.string===source?{text:source,offset:0,positions:Array.from({length:source.length+1},(_,i)=>i)}:null;
    if(context)contexts.set(this,context);
    while(this.i<this.string.length){
      const begin=this.i,c=this.getCodePoint(),frame={parser:this,nodes:[],start:context&&this.string===context.text?context.positions[begin]:null};
      this.i+=c.length;frames.push(frame);
      try{this.parse('character',[this,c]);}
      finally{
        frames.pop();
        // MathJax 为无花括号的数字上下标插入空格；只映射这一可验证的插入，不猜宏展开。
        if(context&&this.string!==context.text&&['^','_'].includes(c)){
          let at=0;while(at<context.text.length&&context.text[at]===this.string[at])at++;
          if(this.string===context.text.slice(0,at)+' '+context.text.slice(at)){
            context.positions.splice(at,0,context.positions[at]);
            context.text=this.string;
          }
        }
        if(frame.start!==null&&this.string===context.text){
          const start=codepoint(frame.start),end=codepoint(context.positions[this.i]);
          for(const node of frame.nodes){
            if(!node.attributes||node.attributes.getExplicit('data-source-start')!==undefined)continue;
            node.attributes.set('data-source-start',String(start));
            node.attributes.set('data-source-end',String(end));
            if(node.isToken)node.attributes.set('data-source-token','true');
            sourceMap.push({start,end,kind:node.kind,token:!!node.isToken});
          }
        }
      }
    }
  };
  factory.create=function(...args){
    const node=create.apply(this,args);
    if(args[0]==='node')frames.at(-1)?.nodes.push(node);
    return node;
  };
  try{return {result:compile(),sourceMap};}
  finally{prototype.Parse=parse;prototype.GetArgument=argument;prototype.GetBrackets=brackets;factory.create=create;SVGWrapper.prototype.standardSVGnode=svgNode;}
}
