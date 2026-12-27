import {check} from './framework.mjs';

const previews=new Map();
export const digest=async x=>Array.from(new Uint8Array(await crypto.subtle.digest(
  'SHA-256',new TextEncoder().encode(JSON.stringify(x))))).join('.');
export function preview(intent,revision,slug) {
  const id=crypto.randomUUID();
  for(const [key,value] of previews) if(value.expires<=Date.now()) previews.delete(key);
  if(previews.size>=64) previews.delete(previews.keys().next().value);
  previews.set(id,{intent,revision,slug,expires:Date.now()+300000});
  return id;
}

export function consume(id,intent,revision) {
  const plan=previews.get(id);
  check(plan && plan.intent===intent && Date.now()<plan.expires,'preview_expired');
  previews.delete(id);
  check(plan.revision===revision,'version_conflict');
  return plan;
}

export function validateDoc(d,ref,owner) {
  check(d?.book_id===ref.book_id && d?.id===ref.doc_id && d?.slug===ref.slug &&
    d.user_id===owner,'out_of_scope');
  check(d.format==='lake' && typeof d.title==='string' && d.title.trim(),'unsupported_format');
}

export async function edit(ctx,ref) {
  const {data:d}=await ctx.get('docs/'+ref.slug,{book_id:ref.book_id,mode:'edit'});
  validateDoc(d,ref,ctx.owner);
  return d;
}

export function synchronized(d) {
  return d.body_draft_asl===d.body_asl && d.body_draft===d.body &&
    (!d.title_draft || d.title_draft===d.title);
}

export async function unchangedAccount(ctx) {
  check(await ctx.user()===ctx.owner,'account_changed');
  check(!ctx.signal.aborted,'timeout');
}

export function revisionOf(doc) {
  return digest([doc.title,doc.public,doc.content_updated_at,doc.draft_version,doc.status,doc.body_asl,doc.body]);
}

export async function catalog(ctx) {
  const {data}=await ctx.get('catalog_nodes',{book_id:ctx.book.id});
  check(Array.isArray(data) && data.every(n=>typeof n.uuid==='string' && n.uuid &&
    (!n.book_id || n.book_id===ctx.book.id)) && new Set(data.map(n=>n.uuid)).size===data.length,'out_of_scope');
  return data;
}

export function checkParent(nodes,parent) {
  if(parent) check(nodes.some(n=>n.uuid===parent && n.type==='TITLE'),'invalid_parent');
}

export const placement=parent=>parent?{action:'appendChild',target_uuid:parent}:{};

export function checkName(name) {
  check(name.trim()===name && !/[\u0000-\u001f\u200b\ud800-\udfff]/u.test(name),'bad_request');
}

export function privateBook(ctx,book=ctx.book) {
  check(book && book.user_id===ctx.owner,'out_of_scope');
  check(book.public===0,'private_book_required');
  return [book.id,book.slug,book.name,book.public];
}

export async function privateDoc(ctx) {
  const doc=await edit(ctx,ctx.args);
  check(doc.public===0 && doc.status===1 && typeof doc.body_asl==='string' &&
    typeof doc.body==='string' && Number.isSafeInteger(doc.draft_version),'out_of_scope');
  check(synchronized(doc),'draft_conflict');
  return doc;
}

// Every management command rebuilds its snapshot before consuming a one-use preview.
export async function change(ctx,snapshot,summary,apply) {
  const {tool,account,owner,args,writeAllowed}=ctx;
  const {dry_run,preview_id,...params}=args;
  const intent=await digest([tool,account,owner,Object.keys(params).sort().map(k=>[k,params[k]])]);
  const revision=await digest(snapshot);
  const ref={operation:tool,...params,...summary};
  if(dry_run!==false) return {...ref,dry_run:true,write_enabled:writeAllowed,expires_in:300,
    preview_id:preview(intent,revision)};
  check(writeAllowed && ctx.write,'write_disabled');
  const plan=consume(preview_id,intent,revision);
  await unchangedAccount(ctx);
  check(Date.now()<plan.expires,'preview_expired');
  try {
    return {...ref,...await apply(),verified:true,dry_run:false};
  } catch {
    throw Error('operation_unconfirmed');
  }
}
