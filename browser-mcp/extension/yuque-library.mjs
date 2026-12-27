import {check} from './framework.mjs';
import {catalog,change,checkName,checkParent,privateBook} from './yuque-common.mjs';

const positive=id=>Number.isSafeInteger(id) && id>0;
const members=group=>group.books.map(b=>b.id);
const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const groupId=g=>g.id??0;
const stackState=stacks=>stacks.map(g=>[groupId(g),g.name,members(g)]);
const byId=(stacks,id)=>stacks.find(g=>groupId(g)===id);
const findBook=(stacks,id)=>stacks.flatMap(g=>g.books).find(b=>b.id===id);

export function listGroups(stacks) {
  check(new Set(stacks.map(groupId)).size===stacks.length && stacks.every(g=>positive(groupId(g)) || groupId(g)===0));
  return {groups:stacks.map((g,index)=>({group_id:groupId(g),name:g.name,position:index+1,
    book_ids:members(g)}))};
}

async function refresh(ctx) {
  const {data}=await ctx.get('mine/book_stacks');
  check(Array.isArray(data) && data.every(g=>Array.isArray(g.books)));
  listGroups(data);
  return data;
}

async function groupChange(ctx) {
  const {tool,args,stacks,write}=ctx;
  const {group_id,name,position}=args;
  const group=byId(stacks,group_id);
  if(tool!=='create_group') check(group && positive(group_id),'out_of_scope');
  if(name) check(!stacks.some(g=>g.name===name),'duplicate_title');
  if(tool==='delete_group') check(!group.books.length,'has_children');
  if(tool==='sort_group') {
    check(position<=stacks.length,'bad_request');
    check(stacks[position-1]!==group,'no_change');
  }
  return change(ctx,stackState(stacks),{previous_name:group?.name},async()=>{
    let id=group_id;
    if(tool==='create_group') {
      const {data}=await write('POST','mine/book_stack',{target_rank:0});
      id=data?.id;
      check(positive(id) && !byId(stacks,id));
      const fresh=byId(await refresh(ctx),id);
      check(fresh && !fresh.books.length && fresh.name===data.name);
    }
    const path='book_stacks/'+id;
    if(name) await write('PUT',path,{name,type:'user_books'});
    else if(tool==='delete_group') await write('DELETE',path,{has_map:true});
    else await write('PUT',path+'/sort',{target_rank:position-1,handle_default:true});
    const after=await refresh(ctx);
    const found=byId(after,id);
    if(tool==='delete_group') check(!found);
    else {
      check(found && same(members(found),group?members(group):[]));
      if(name) check(found.name===name);
      if(position) check(after[position-1]===found);
    }
    return {group_id:id};
  });
}

async function moveBook(ctx,identity) {
  const {stacks,book,args}=ctx;
  const sources=stacks.filter(g=>members(g).includes(book.id));
  const source=sources[0],target=byId(stacks,args.group_id);
  check(sources.length===1 && target,'out_of_scope');
  check(target!==source,'no_change');
  const ids=[...members(source),...members(target)];
  check(ids.every(positive) && new Set(ids).size===ids.length,'out_of_scope');
  const sourceBookIds=members(source).filter(id=>id!==book.id);
  const targetBookIds=[...members(target),book.id];
  return change(ctx,[identity,stackState([source,target])],{previous_group_id:groupId(source),
    group_name:target.name,book_name:book.name},async()=>{
    await ctx.write('PUT','mine/book_stack/move',{targetStackId:target.id,sourceStackId:source.id,
      sourceBookIds,targetBookIds});
    const after=await refresh(ctx);
    check(same(members(byId(after,args.group_id)),targetBookIds) &&
      same(members(byId(after,groupId(source))),sourceBookIds));
    return {};
  });
}

export async function library(ctx) {
  const {tool,args,stacks,book,write,owner}=ctx;
  listGroups(stacks);
  if(args.name) checkName(args.name);
  if(['create_group','rename_group','delete_group','sort_group'].includes(tool)) return groupChange(ctx);
  check(['create_book','rename_book','move_book','delete_book'].includes(tool),'bad_request');
  const {name,book_id}=args;
  if(name) check(!stacks.some(g=>g.books.some(b=>b.name===name)),'duplicate_title');
  if(tool==='create_book') {
    return change(ctx,stackState(stacks),{public:0},async()=>{
      const slug=crypto.randomUUID().replaceAll('-','').slice(0,16);
      const {data}=await write('POST','books',{user_id:owner,type:'Book',public:0,name,slug});
      check(positive(data?.id) && !findBook(stacks,data.id));
      const created=findBook(await refresh(ctx),data.id);
      check(created);
      privateBook(ctx,created);
      check(created.name===name && created.slug===slug);
      return {book_id:created.id,slug};
    });
  }
  const identity=privateBook(ctx);
  if(tool==='move_book') return moveBook(ctx,identity);
  if(tool==='delete_book') {
    check(args.expected_name===book.name,'out_of_scope');
    const {data,meta}=await ctx.get('docs',{book_id});
    check(Array.isArray(data) && !data.length && [0,-1].includes(meta?.total) &&
      book.items_count===0 && !(await catalog(ctx)).length,'has_children');
  }
  return change(ctx,identity,{previous_name:book.name},async()=>{
    const removing=tool==='delete_book';
    await write(removing?'DELETE':'PUT','books/'+book_id,removing?{}:{name});
    const after=await refresh(ctx);
    const found=findBook(after,book_id);
    if(removing) check(!found && after.flatMap(members).length===stacks.flatMap(members).length-1);
    else check(found && found.name===name && found.slug===book.slug && found.public===0 && found.user_id===owner);
    return {};
  });
}

const parent=n=>n.parent_uuid||null;
export async function directory(ctx) {
  const identity=privateBook(ctx);
  const nodes=await catalog(ctx);
  const {uuid,title,parent_uuid,target_uuid,position,book_id}=ctx.args;
  const index=new Map(nodes.map(n=>[n.uuid,n]));
  const node=index.get(uuid);
  check(node?.type==='TITLE','out_of_scope');
  const payload={book_id,format:'list',node_uuid:uuid};
  let destination=parent(node);
  switch(ctx.tool) {
    case 'rename_directory':
      checkName(title);
      check(title!==node.title,'no_change');
      Object.assign(payload,{action:'edit',title});
      break;
    case 'delete_directory':
      check(!nodes.some(n=>parent(n)===uuid),'has_children');
      payload.action='remove';
      break;
    case 'move_directory': {
      destination=parent_uuid??null;
      checkParent(nodes,destination);
      check(destination!==parent(node),'no_change');
      const seen=new Set([uuid]);
      for(let id=destination;id;id=parent(index.get(id))) {
        check(index.has(id) && !seen.has(id),'invalid_parent');
        seen.add(id);
      }
      const target=destination??nodes.findLast(n=>!parent(n))?.uuid;
      check(target,'invalid_parent');
      Object.assign(payload,{action:destination?'appendChild':'moveAfter',target_uuid:target});
      break;
    }
    case 'sort_directory': {
      const other=index.get(target_uuid);
      check(other && other!==node && parent(other)===destination,'invalid_parent');
      Object.assign(payload,{action:position==='before'?'moveBefore':'moveAfter',target_uuid});
      break;
    }
    default: throw Error('bad_request');
  }
  if(title || ctx.tool==='move_directory') check(!nodes.some(n=>n!==node && parent(n)===destination &&
    n.title===(title??node.title)),'duplicate_title');
  return change(ctx,[identity,nodes],{previous_title:node.title,previous_parent_uuid:parent(node)},async()=>{
    await ctx.write('PUT','catalog_nodes',payload);
    const after=await catalog(ctx),byUuid=new Map(after.map(n=>[n.uuid,n]));
    const saved=byUuid.get(uuid);
    check(after.length===nodes.length-(payload.action==='remove'?1:0));
    for(const old of nodes) if(old!==node) {
      const next=byUuid.get(old.uuid);
      check(next && next.type===old.type && next.doc_id===old.doc_id && parent(next)===parent(old));
    }
    if(payload.action==='remove') check(!saved);
    else check(saved?.type==='TITLE' && parent(saved)===destination && saved.title===(title??node.title));
    if(position) {
      const siblings=after.filter(n=>parent(n)===destination).map(n=>n.uuid);
      check(siblings.indexOf(uuid)===siblings.indexOf(target_uuid)+(position==='before'?-1:1));
    }
    return {};
  });
}
