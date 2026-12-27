import {check} from './framework.mjs';

// Ignore headings inside tables, cards and quotes. Preserve original source offsets.
function scan(source,html) {
  const tags=/<!--[^]*?-->|<(?:[^"'<>]|"[^"]*"|'[^']*')*>|[^<]+/gy;
  const stack=[],heads=[];
  let cursor=0,end=source.length,root=false;
  for(const match of source.matchAll(tags)) {
    const part=match[0];
    cursor=match.index+part.length;
    const tag=/^<(\/?)([\w:-]+)/.exec(part);
    if(!tag) continue;
    const name=tag[2].toLowerCase();
    if(tag[1]) {
      check(stack.pop()===name,'unsupported_format');
      if(html && !stack.length) end=match.index;
      if(stack.length===Number(html) && /^h[1-6]$/.test(name)) heads.at(-1).body=cursor;
      continue;
    }
    if(part.endsWith('/>') || /^(meta|br|wbr|img|hr|input|col|source|link)$/.test(name)) continue;
    if(html && !stack.length) {
      check(!root && name==='div' && /\bclass="lake-content"/.test(part),'unsupported_format');
      root=true;
    }
    if(stack.length===Number(html) && /^h[1-6]$/.test(name)) {
      const id=/\sid=["']([^"']+)["']/.exec(part)?.[1];
      heads.push({id,level:Number(name[1]),start:match.index});
    }
    stack.push(name);
  }
  check(cursor===source.length && !stack.length && (!html || root),'unsupported_format');
  return {heads,end};
}

function range(source,id,html=false) {
  const {heads,end}=scan(source,html);
  const index=heads.findIndex(h=>h.id===id);
  check(index>=0 && heads.findLastIndex(h=>h.id===id)===index,'invalid_section');
  const head=heads[index];
  let next=index+1;
  while(next<heads.length && heads[next].level>head.level) next++;
  return {...head,end:heads[next]?.start??end,children:heads.slice(index+1,next),
    outline:heads.map(h=>[h.id,h.level])};
}

export function readSection(content,id) {
  const {start,end}=range(content,id);
  return content.slice(start,end);
}

// If a replacement only names existing code blocks and removes headings, retain
// the editor's card settings and the anchors of surviving headings.
function matchCodeSection(lake,html,a,b,items) {
  if(!items?.some(item=>item.type==='code' && item.name) ||
     !items.every(item=>item.type==='heading' || item.type==='code')) return;
  const originals=[];
  let index=0,cursor=a.body;
  const card=/<card\b[^<>]*><\/card>/y;
  for(let i=0;cursor<a.end;) {
    const item=items[index];
    const head=a.children[i];
    if(head?.start===cursor) {
      const raw=lake.slice(cursor,head.body);
      cursor=head.body;
      const other=b.children[i++];
      if(item?.type!=='heading' || item.level!==head.level) continue;
      const label=raw.match(/^<h[1-6][^<>]*>(?:<span[^<>]*>)?([^<>]*)(?:<\/span>)?<\/h[1-6]>$/)?.[1];
      if(label!==item.text.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')) continue;
      originals[index++]={lake:raw,html:html.slice(other.start,other.body)};
      continue;
    }
    card.lastIndex=cursor;
    const match=card.exec(lake);
    if(!match || item?.type!=='code' || !/\sname="codeblock"/.test(match[0])) return;
    const payload=/\svalue="data:([^"]+)"/.exec(match[0])?.[1];
    if(!payload) return;
    let value;
    try {value=JSON.parse(decodeURIComponent(payload));} catch {return;}
    if(value?.mode!==item.language || value.code!==item.code) return;
    value.name=item.name??'';
    const encoded=encodeURIComponent(JSON.stringify(value));
    const id=/\sid="([\w-]+)"/.exec(match[0])?.[1]??value.id;
    originals[index++]={lake:match[0].replace('data:'+payload,'data:'+encoded),
      id:typeof id==='string' && /^[\w-]+$/.test(id)?id:undefined};
    cursor=card.lastIndex;
  }
  if(index===items.length && cursor===a.end) return originals;
}

export function editSection(lake,html,args,render) {
  const {section_id:id,section_action:action,include_subsections:include}=args;
  const a=range(lake,id),b=range(html,id,true);
  check(JSON.stringify(a.outline)===JSON.stringify(b.outline),'invalid_section');
  if(['replace','delete'].includes(action)) {
    check(!a.children.length || include,'has_children');
  }
  if(['replace','append'].includes(action)) {
    check(!args.blocks?.some(item=>item.type==='heading' && item.level<=a.level),'invalid_section');
  }
  const addition=render(action==='replace'?matchCodeSection(lake,html,a,b,args.blocks):undefined);
  function splice(source,section,fragment) {
    const {start,body,end}=section;
    switch(action) {
      case 'insert_before': return source.slice(0,start)+fragment+source.slice(start);
      case 'insert_after': case 'append': return source.slice(0,end)+fragment+source.slice(end);
      case 'replace': return source.slice(0,body)+fragment+source.slice(end);
      case 'delete': return source.slice(0,start)+source.slice(end);
      default: throw Error('bad_request');
    }
  }
  const body_asl=splice(lake,a,addition?.lake);
  check(body_asl.trim() && body_asl.replace(/<!doctype[^>]*>|<meta\b[^>]*>/gi,'').trim(),'unsupported_format');
  return {body_asl,body_html:splice(html,b,addition?.html)};
}
