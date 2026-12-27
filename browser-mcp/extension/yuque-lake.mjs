import {editSection} from './yuque-sections.mjs';
import {renderBlocks} from './yuque-blocks.mjs';
import {check} from './framework.mjs';

const escape = s => s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const lakeStart = '<!doctype lake><meta name="doc-version" content="1" /><meta name="viewport" content="fixed" />'+
  '<meta name="typography" content="classic" /><meta name="paragraphSpacing" content="relax" />';
const htmlStart = '<!doctype html><div class="lake-content" typography="classic">';

export function validateText({text,old_text:old,title,blocks,section_id,section_action,include_subsections}) {
  check(!!section_id===!!section_action && !(section_id && old),'bad_request');
  check(include_subsections===undefined || ['replace','delete'].includes(section_action),'bad_request');
  if(section_action==='delete') {
    check(text===undefined && blocks===undefined,'bad_request');
    return;
  }
  check((text===undefined)!==(blocks===undefined),'bad_request');
  for (const value of [text,old,title]) {
    if (value!==undefined) check(!/[\u0000-\u0009\u000b-\u001f\u200b\ud800-\udfff]/u.test(value),'bad_request');
  }
  check(!old?.includes('\n'),'bad_request');
  if(text!==undefined) check(text.trim()===text && !text.includes('\n\n'),'bad_request');
  if (title) check(!title.includes('\n') && title.trim()===title,'bad_request');
  check(!old || text!==old,'no_change');
}

// Work on source offsets so untouched tags, card payloads and whitespace stay byte-for-byte intact.
function replaceOne(source,old,text,fragment,html=false) {
  const encoded=escape(old);
  const tokens = /<!--[^]*?-->|<(?:[^"'>]|"[^"]*"|'[^']*')*>|[^<]+/gy;
  const protectedTags = new Set(['a','pre','code','card','script','style','svg','math']);
  const skip=[],parents=[];
  let paragraph;
  let found=-1, end=0, cursor=0;
  for(const match of source.matchAll(tokens)) {
    const part=match[0];
    cursor=match.index+part.length;
    if(part.startsWith('<')) {
      const tag=/^<(\/?)([\w:-]+)/.exec(part);
      if(!tag) continue;
      const name=tag[2].toLowerCase();
      if(fragment) {
        if(tag[1]) {
          const start=parents.pop();
          check(start?.name===name,'unsupported_format');
          if(paragraph && start.index===paragraph.start) paragraph.end=cursor;
        } else if(!part.endsWith('/>') && !/^(meta|br|wbr|img|hr|input|col|source|link)$/.test(name)) {
          parents.push({name,index:match.index});
        }
      }
      if(tag[1]) {
        if(skip.at(-1)===name) skip.pop();
      } else if(!part.endsWith('/>') && (skip.includes(name) || protectedTags.has(name) ||
                 /\bdata-card-name\s*=/i.test(part))) {
        skip.push(name);
      }
      continue;
    }
    if(skip.length) continue;
    const i=part.indexOf(encoded);
    if(i<0) continue;
    check(found<0 && i===part.lastIndexOf(encoded),'ambiguous_text');
    for(const entity of part.matchAll(/&(?:#(?:x[\da-f]+|\d+)|[a-z][\da-z]*);/gi)) {
      const inside=pos=>entity.index<pos && pos<entity.index+entity[0].length;
      check(!inside(i) && !inside(i+encoded.length),'text_not_found');
    }
    if(fragment) {
      const path=parents.map(p=>p.name).join('/');
      const prefix=html?'div/':'';
      check((path===prefix+'p' || path===prefix+'p/span') && part===encoded,'paragraph_required');
      paragraph={start:parents[html?1:0].index};
    }
    found=match.index+i;
    end=found+encoded.length;
  }
  check(cursor===source.length && !skip.length,'unsupported_format');
  check(found>=0,'text_not_found');
  if(fragment) {
    const {start,end:finish}=paragraph;
    check(finish && !parents.length,'unsupported_format');
    // Drop only a plain paragraph. Inline siblings, links, formatting and cards must survive.
    const clean=source.slice(start,finish).replace(/<([a-z]+)(?:\s+[^<>]*)?>/gi,'<$1>');
    check(clean==='<p>'+encoded+'</p>' || clean==='<p><span>'+encoded+'</span></p>','paragraph_required');
    return source.slice(0,start)+fragment+source.slice(finish);
  }
  return source.slice(0,found)+escape(text).replaceAll('\n','<br />')+source.slice(end);
}

export function compose(doc,args,summary,urls) {
  const {old_text:old,text,blocks}=args;
  const lake=doc?.body_asl??lakeStart;
  const html=doc?.body??htmlStart+'</div>';
  if(args.section_id) {
    const items=blocks??text?.split('\n').map(line=>({type:'paragraph',text:line}));
    return editSection(lake,html,args,originals=>items && renderBlocks(items,summary,urls,originals));
  }
  const rich=blocks?renderBlocks(blocks,summary,urls):null;
  if(old) return {
    body_asl:replaceOne(lake,old,text,rich?.lake),
    body_html:replaceOne(html,old,text,rich?.html,true)
  };
  check(/<div\b[^>]*class="lake-content"/.test(html) && /<\/div>\s*$/.test(html),'unsupported_format');
  if(!rich) {
    const suffix=lake.replace(/<\/(?:p|li|h[1-6])>/gi,'\n').replace(/<[^<>]*>/g,'')
      .replaceAll('\u200b','').trimEnd();
    check(!suffix.endsWith(escape(text)),'no_change');
  }
  const addition=rich??renderBlocks(text.split('\n').map(line=>({type:'paragraph',text:line})));
  const pos=html.lastIndexOf('</div>');
  return {body_asl:lake+addition.lake,body_html:html.slice(0,pos)+addition.html+html.slice(pos)};
}
