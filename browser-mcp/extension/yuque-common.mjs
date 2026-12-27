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
