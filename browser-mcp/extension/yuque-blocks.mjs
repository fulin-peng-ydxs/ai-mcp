import {imageURL} from './yuque-images.mjs';
import {check,integer,text} from './framework.mjs';

const list=(items,maxItems)=>({type:'array',minItems:1,maxItems,items});
const block=(type,properties,required)=>({
  type:'object',additionalProperties:false,required:['type',...required],
  properties:{type:{type:'string',enum:[type]},...properties}
});
const run={type:'object',additionalProperties:false,required:['text'],properties:{
  text:{type:'string',maxLength:16000},bold:{type:'boolean'},italic:{type:'boolean'},
  code:{type:'boolean'},href:text(2048,'^https?://[^\\s]+$')
}};
const cell={type:'string',maxLength:2000};
const imageProps={alt:text(200),width:integer(1,1600)};
export const blocks=list({oneOf:[
  block('paragraph',{text:text(16000),bold:{type:'boolean'},italic:{type:'boolean'}},['text']),
  block('paragraph',{runs:list(run,256)},['runs']),
  block('heading',{level:integer(1,6),text:text(256)},['level','text']),
  block('code',{name:{...text(256,'^[^\\r\\n\\t\\u2028\\u2029]+$'),description:'语雀代码块名称，显示在代码块工具栏中'},
    language:text(40,'^[a-zA-Z0-9_+#.-]+$'),code:text(64000)},['language','code']),
  block('table',{rows:list(list(cell,24),100)},['rows']),
  block('image',{...imageProps,src:text(4096,'^https://.+$')},['src']),
  block('image',{...imageProps,file:{...text(160),description:'state/images/ 内的 PNG 或 JPEG 文件名'}},['file']),
  block('image',{...imageProps,data:{...text(2796204),description:'PNG 或 JPEG 的标准 Base64，不带前缀'}},['data'])
]},128);
blocks.description='按顺序写入正文，与 text、markdown 互斥。表格首行为表头。图片链接可能公开。';

const hex=async bytes=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),
  b=>b.toString(16).padStart(2,'0')).join('');

function dimensions(bytes) {
  const v=new DataView(bytes.buffer);
  if(bytes.length>=33 && v.getUint32(0)===0x89504e47 && v.getUint32(4)===0x0d0a1a0a &&
     v.getUint32(8)===13 && v.getUint32(12)===0x49484452) {
    return {mime:'image/png',width:v.getUint32(16),height:v.getUint32(20)};
  }
  if(bytes.length>=12 && v.getUint16(0)===0xffd8) {
    for(let i=2;i+9<bytes.length && bytes[i]===255;) {
      const marker=bytes[i+1], size=v.getUint16(i+2);
      if(size<2 || i+size+2>bytes.length || marker===0xda) break;
      if([0xc0,0xc1,0xc2].includes(marker) && size>=8)
        return {mime:'image/jpeg',width:v.getUint16(i+7),height:v.getUint16(i+5)};
      i+=size+2;
    }
  }
  throw Error('invalid_image');
}

async function imageInfo(data) {
  check(typeof data==='string','invalid_image');
  let bytes;
  try {
    const raw=atob(data);
    check(btoa(raw)===data,'invalid_image');
    bytes=Uint8Array.from(raw,c=>c.charCodeAt(0));
  } catch {throw Error('invalid_image');}
  const {mime,width,height}=dimensions(bytes);
  check(width && height && width<=16384 && height<=16384 && width*height<=25000000,'invalid_image');
  if(globalThis.createImageBitmap) {
    const bitmap=await createImageBitmap(new Blob([bytes],{type:mime})).catch(()=>null);
    check(bitmap,'invalid_image');
    bitmap.close();
  }
  return {mime,width,height,size:bytes.length,sha256:await hex(bytes)};
}

const singleLine=s=>!/[\r\n\t]/.test(s);
export async function inspectBlocks(items) {
  const summary=[];
  let size=0,images=0,cells=0;
  for(const b of items) {
    const strings=b.runs?.map(r=>r.text)??b.rows?.flat()??[b.text,b.code,b.alt,b.name].filter(s=>s!==undefined);
    for(const value of strings) {
      check(!/[\u0000-\u0008\u000b\u000c\u000e-\u001f\ud800-\udfff]/u.test(value),'bad_request');
      if(b.type!=='code') check(singleLine(value),'bad_request');
      size+=value.length;
    }
    check(size<=100000,'too_large');
    if(b.runs) {
      check(strings.join('').trim() && strings.join('').length<=16000,'bad_request');
      for(const r of b.runs) {
        if(!r.href) continue;
        check(URL.canParse(r.href),'bad_request');
        const link=new URL(r.href);
        check(!link.username && !link.password && ['http:','https:'].includes(link.protocol),'bad_request');
        size+=r.href.length;
      }
      check(size<=100000,'too_large');
      summary.push({type:b.type,text:strings.join('').slice(0,256),chars:strings.join('').length,
        links:b.runs.filter(r=>r.href).map(r=>r.href)});
    } else if(b.type==='table') {
      check(b.rows.every(row=>row.length===b.rows[0].length),'bad_request');
      cells+=b.rows.length*b.rows[0].length;
      check(cells<=2500,'too_large');
      summary.push({type:b.type,rows:b.rows.length,columns:b.rows[0].length,header:b.rows[0].map(c=>c.slice(0,60))});
    } else if(b.type==='image') {
      check(++images<=6,'too_large');
      const info=b.src ? {src:imageURL(b.src)} : await imageInfo(b.data);
      summary.push({type:b.type,alt:b.alt,displayWidth:b.width,...info});
    } else if(b.type==='code') {
      summary.push({type:b.type,language:b.language,...(b.name && {name:b.name}),
        chars:b.code.length,sha256:await hex(new TextEncoder().encode(b.code))});
    } else {
      summary.push({...b,text:b.text.slice(0,256),chars:b.text.length});
    }
  }
  check(summary.reduce((n,b)=>n+(b.size??0),0)<=2*1024*1024,'too_large');
  return summary;
}

const escape=s=>s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const attr=s=>escape(s).replaceAll('"','&quot;');
const id=()=> 'u'+crypto.randomUUID().replaceAll('-','').slice(0,16);

// Produce both representations from the same sequence of nodes and IDs.
export function renderBlocks(items,summary,urls=[],originals=[]) {
  const ids=[];
  function render(lake) {
    let cursor=0;
    function identity(existing) {
      if(lake) ids.push(existing??id());
      const key=ids[cursor++];
      return (lake?' data-lake-id="'+key+'"':'')+' id="'+key+'"';
    }
    function paragraph(tag,value,bold,italic,runs) {
      const node=identity();
      const inner=(runs??[{text:value,bold,italic}]).map(run=>{
        let part='<span'+identity()+'>'+escape(run.text)+'</span>';
        if(run.code) part='<code>'+part+'</code>';
        if(run.bold) part='<strong>'+part+'</strong>';
        if(run.italic) part='<em>'+part+'</em>';
        if(run.href) part='<a href="'+attr(run.href)+'">'+part+'</a>';
        return part;
      }).join('');
      return '<'+tag+node+(lake?'':' class="ne-'+tag+'"')+'>'+inner+'</'+tag+'>';
    }
    function card(type,name,value,node) {
      return '<card type="'+type+'" name="'+name+'" value="data:'+
        encodeURIComponent(JSON.stringify(value))+'"'+node+'></card>';
    }
    return items.map((b,i)=>{
      const original=originals[i];
      if(b.type==='heading') {
        if(original) return lake?original.lake:original.html;
        return paragraph('h'+b.level,b.text);
      }
      if(b.type==='paragraph') return paragraph('p',b.text,b.bold,b.italic,b.runs);
      if(b.type==='code') {
        const node=identity(original?.id);
        if(lake && original) return original.lake;
        if(lake) return card('block','codeblock',{mode:b.language,code:b.code,name:b.name,hideToolbar:false},node);
        return '<pre'+node+' class="ne-codeblock language-'+attr(b.language)+'" data-language="'+attr(b.language)+
          '"'+(b.name?' data-name="'+attr(b.name)+'"':'')+'><code>'+escape(b.code)+'</code></pre>';
      }
      if(b.type==='table') {
        const cols=b.rows[0].length, width=Math.max(100,Math.floor(640/cols));
        let out='<table'+identity()+' class="'+(lake?'lake':'ne')+'-table" style="width: '+width*cols+'px">'+
          '<colgroup>'+('<col width="'+width+'"/>').repeat(cols)+'</colgroup><tbody>';
        for(const [row,cells] of b.rows.entries()) {
          out+='<tr'+identity()+'>';
          for(const cell of cells) out+='<td'+identity()+'>'+paragraph('p',cell,row===0)+'</td>';
          out+='</tr>';
        }
        return out+'</tbody></table>';
      }
      check(b.type==='image','bad_request');
      if(b.src) {
        const p=identity(),node=identity(),src=summary[i].src,alt=b.alt??'';
        const image=lake?card('inline','image',{src,alt,status:'done',width:b.width},node):
          '<img'+node+' class="ne-image" src="'+attr(src)+'" alt="'+attr(alt)+'"'+
          (b.width?' width="'+b.width+'"':'')+' style="max-width:100%;height:auto" />';
        return '<p'+p+'>'+image+'</p>';
      }
      const {width:w,height:h,size,mime}=summary[i];
      const width=b.width??Math.min(640,w),height=Math.max(1,Math.round(h*width/w));
      const p=identity(),node=identity(),src=urls[i]??'',alt=b.alt??'';
      const image=lake?card('inline','image',{src,alt,name:mime==='image/png'?'image.png':'image.jpg',
        status:'done',size,width,height,originalWidth:w,originalHeight:h,original:{width:w,height:h},ratio:1},node):
        '<img'+node+' class="ne-image" src="'+attr(src)+'" alt="'+attr(alt)+'" width="'+width+
        '" height="'+height+'" style="max-width:100%;height:auto" />';
      return '<p'+p+'>'+image+'</p>';
    }).join('');
  }
  return {lake:render(true),html:render(false)};
}
