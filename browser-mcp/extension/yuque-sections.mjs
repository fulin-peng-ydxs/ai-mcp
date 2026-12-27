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
  return {...head,end:heads[next]?.start??end,children:next-index-1,
    outline:heads.map(h=>[h.id,h.level])};
}

export function readSection(content,id) {
  const {start,end}=range(content,id);
  return content.slice(start,end);
}

export function editSection(lake,html,args,addition) {
  const {section_id:id,section_action:action,include_subsections:include}=args;
  const a=range(lake,id),b=range(html,id,true);
  check(JSON.stringify(a.outline)===JSON.stringify(b.outline),'invalid_section');
  if(['replace','delete'].includes(action)) {
    check(!a.children || include,'has_children');
  }
  if(['replace','append'].includes(action)) {
    check(!args.blocks?.some(item=>item.type==='heading' && item.level<=a.level),'invalid_section');
  }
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
