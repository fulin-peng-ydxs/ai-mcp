import {check} from './framework.mjs';
import {change,edit,privateBook,privateDoc,revisionOf} from './yuque-common.mjs';
import {save} from './yuque-write.mjs';

function versionInfo(v,args) {
  check(Number.isSafeInteger(v?.id) && v.id>0 && v.doc_id===args.doc_id &&
    (v.book_id===undefined || v.book_id===args.book_id),'out_of_scope');
  return {version_id:v.id,name:v.name,title:v.title,created_at:v.created_at,updated_at:v.updated_at};
}

async function readVersion(ctx,id) {
  const {data:v}=await ctx.get('doc_versions/'+id);
  const info=versionInfo(v,ctx.args);
  check(v.id===id,'out_of_scope');
  check(v.format==='lake' && typeof v.content==='string','unsupported_format');
  return {...info,format:v.format,content:v.content,html:v.content_html};
}

export async function history(ctx) {
  const {tool,args}=ctx;
  const {doc_id,version_id,to_version_id,offset=0,limit=50}=args;
  const scope=privateBook(ctx);
  const doc=tool==='rollback_doc'?await privateDoc(ctx):await edit(ctx,args);
  check(doc.public===0 && doc.status===1,'out_of_scope');
  if(tool==='list_doc_versions') {
    const {data,meta}=await ctx.get('doc_versions',{doc_id,offset,limit});
    check(Array.isArray(data) && data.length<=limit);
    const versions=data.map(v=>versionInfo(v,args));
    const next=offset+versions.length;
    const total=Number.isSafeInteger(meta?.total) && meta.total>=0?meta.total:null;
    const more=total===null?versions.length===limit:next<total;
    return {doc_id,versions,offset,total,next_offset:versions.length && more?next:null};
  }
  const {html,...version}=await readVersion(ctx,version_id);
  if(tool==='get_doc_version') return {doc_id,...version};
  if(tool==='diff_doc_versions') {
    const latest=to_version_id?await readVersion(ctx,to_version_id):{content:doc.body_asl,title:doc.title};
    check(typeof latest.content==='string','unsupported_format');
    check(new TextEncoder().encode(JSON.stringify([version.content,latest.content])).length<10000000,'too_large');
    return {doc_id,version_id,to_version_id:to_version_id??null,from_title:version.title,to_title:latest.title,
      before:version.content,after:latest.content};
  }
  check(tool==='rollback_doc','bad_request');
  check(typeof html==='string' && html && version.content,'unsupported_format');
  check(version.content!==doc.body_asl,'no_change');
  // The version API omits the doctype that the content API adds on save.
  const fragment=html.replace(/^<!doctype html>\s*/i,'');
  check(/^<div\b[^>]*class="lake-content"/.test(fragment) && /<\/div>\s*$/.test(fragment),'unsupported_format');
  const body={body_asl:version.content,body_html:'<!doctype html>'+fragment};
  check(new TextEncoder().encode(JSON.stringify(body)).length<3500000,'too_large');
  const ref={...args,title:doc.title,public:doc.public};
  return change(ctx,[scope,await revisionOf(doc),body],{title:doc.title,previous_draft_version:doc.draft_version,
    version_created_at:version.created_at},()=>save(ctx,ref,body,doc.draft_version));
}
