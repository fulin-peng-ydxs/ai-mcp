import {check} from './framework.mjs';
import {inspectBlocks} from './yuque-blocks.mjs';
import {uploadImages} from './yuque-images.mjs';
import {compose,validateText} from './yuque-lake.mjs';

import {preview,consume,edit,validateDoc,synchronized,unchangedAccount,digest,revisionOf,
  catalog,checkParent,placement} from './yuque-common.mjs';

const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const slugForCreate=()=>crypto.randomUUID().replaceAll('-','').slice(0,16);

async function verify(ctx,ref,body,previous) {
  for(let attempt=0;attempt<3;attempt++) {
    if(attempt) await pause(450);
    const d=await edit(ctx,ref);
    check(d.title===ref.title && d.public===ref.public,'update_unconfirmed');
    if(!Number.isSafeInteger(d.draft_version) || d.draft_version<=previous ||
       !synchronized(d) || d.status!==1) continue;
    check(d.body_asl===body.body_asl && d.body===body.body_html,'update_unconfirmed');
    const {data:read}=await ctx.get('docs/'+ref.slug,{book_id:ref.book_id});
    validateDoc(read,ref,ctx.owner);
    if(read.content===body.body_asl && read.title===ref.title && read.public===ref.public &&
        read.draft_version===d.draft_version && read.status===1 && read.content_updated_at) {
      return {draft_version:d.draft_version,content_updated_at:read.content_updated_at};
    }
  }
  throw Error('update_unconfirmed');
}

async function save(ctx,ref,body,version) {
  const response=await ctx.write('PUT','docs/'+ref.doc_id+'/content',{
    format:'lake',...body,draft_version:version,sync_dynamic_data:false,save_type:'user',edit_type:'Lake'
  });
  check(response?.data?.id===ref.doc_id,'update_unconfirmed');
  // A rejected read after a successful PUT does not mean the write failed.
  return verify(ctx,ref,body,version).catch(()=>{ throw Error('update_unconfirmed'); });
}

async function createDraft(ctx,ref) {
  const {data:created}=await ctx.write('POST','docs',{
    book_id:ref.book_id,slug:ref.slug,title:ref.title,type:'Doc',format:'lake',public:0,
    status:0,insert_to_catalog:true,...placement(ctx.args.parent_uuid)
  });
  check(created?.slug===ref.slug && created.book_id===ref.book_id &&
    Number.isSafeInteger(created.id) && created.id>0,'create_unconfirmed');
  ref.doc_id=created.id;
  const fresh=await edit(ctx,ref);
  check(fresh.public===0 && fresh.title===ref.title && (!fresh.title_draft || fresh.title_draft===ref.title) &&
    !fresh.body_asl && !fresh.body_draft_asl && !fresh.body && !fresh.body_draft &&
    fresh.status===0 && fresh.draft_version===0,'create_unconfirmed');
  return fresh;
}

function composeChecked(doc,args,summary,urls) {
  const body=compose(doc,args,summary,urls);
  // The next edit response contains both the draft and published copies.
  const bytes=new TextEncoder().encode(JSON.stringify(body)).length;
  check(bytes<3500000,'too_large');
  return body;
}

async function commit(ctx,ref,doc,body,summary) {
  const creating=ctx.tool==='create_doc';
  const withImages=summary?.some(item=>item.type==='image' && !item.src);
  if(withImages) check(globalThis.chrome?.tabGroups?.update,'upload_unavailable');
  if(creating) {
    doc=await createDraft(ctx,ref);
    await unchangedAccount(ctx);
  }
  if(withImages) {
    const urls=await uploadImages(ctx,ref,summary);
    const current=await edit(ctx,ref);
    check(await revisionOf(current)===await revisionOf(doc) &&
      (creating ? !current.body_draft && !current.body_draft_asl &&
        (!current.title_draft || current.title_draft===ref.title) : synchronized(current)),'version_conflict');
    await unchangedAccount(ctx);
    body=composeChecked(creating?null:doc,ctx.args,summary,urls);
  }
  const result=await save(ctx,ref,body,doc.draft_version);
  if(creating) {
    const {data:nodes}=await ctx.get('catalog_nodes',{book_id:ref.book_id});
    check(nodes.filter(n=>n.type==='DOC' && n.doc_id===ref.doc_id && n.url===ref.slug &&
      ((n.parent_uuid||null)===(ctx.args.parent_uuid??null))).length===1,'create_unconfirmed');
  }
  return result;
}

export async function writeDocument(ctx) {
  const {tool,args,book,base,account,writeAllowed}=ctx;
  const {text,old_text,book_id,doc_id}=args;
  const creating=tool==='create_doc';
  const submit=args.dry_run===false;
  check(args.markdown===undefined,'bad_request'); // Normalized to blocks by the MCP presenter.
  validateText(args);
  const summary=args.blocks ? await inspectBlocks(args.blocks) : undefined;
  const images=summary?.some(item=>item.type==='image' && !item.src);
  ctx.owner=await ctx.user();
  check(book.user_id===ctx.owner,'out_of_scope');
  const intent=await digest([tool,account,ctx.owner,base,book_id,doc_id,args.slug,args.title,old_text,text,
    args.parent_uuid,args.section_id,args.section_action,args.include_subsections,
    args.blocks?.map(b=>Object.entries(b).sort(([a],[b])=>a.localeCompare(b)))]);
  let revision,doc;
  if(creating) {
    check(book.public===0,'private_book_required');
    const {data:docs,meta}=await ctx.get('docs',{book_id});
    check(Array.isArray(docs) && docs.every(d=>d.book_id===book_id && typeof d.title==='string'),'out_of_scope');
    check(!docs.some(d=>d.title===args.title),'duplicate_title');
    const total=meta?.total>=0 ? meta.total : book.items_count;
    check(Number.isSafeInteger(total) && total>=0 && docs.length>=total &&
      new Set(docs.map(d=>d.id)).size===docs.length,'invalid_response');
    const nodes=args.parent_uuid ? await catalog(ctx) : [];
    checkParent(nodes,args.parent_uuid);
    revision=await digest([book.name,book.public,nodes]);
  } else {
    doc=await edit(ctx,args);
    check(synchronized(doc),'draft_conflict');
    check(doc.status===1 && [0,1,2].includes(doc.public) &&
      Number.isSafeInteger(doc.draft_version) && doc.draft_version>=0 &&
      typeof doc.body_asl==='string' && typeof doc.body==='string' && doc.content_updated_at,'unsupported_format');
    revision=await revisionOf(doc);
  }
  const plan=submit ? consume(args.preview_id,intent,revision) : null;
  const slug=creating ? plan?.slug??slugForCreate() : args.slug;
  const ref={book_id,doc_id,slug,title:creating?args.title:doc.title,public:creating?0:doc.public,url:base+'/'+slug};
  const body=composeChecked(doc,args,summary);
  if(!submit) {
    return {...ref,dry_run:true,write_enabled:writeAllowed,preview_id:preview(intent,revision,slug),
      expires_in:300,operation:args.section_action??(creating?'create':old_text?'replace':'append'),text,old_text,
      parent_uuid:args.parent_uuid,section_id:args.section_id,include_subsections:args.include_subsections,
      ...(summary && {blocks:summary}),
      ...(images && {warning:'提交会在独立后台标签组上传图片，私密文档的图片链接也可能无需登录即可访问。'}),
      content_updated_at:doc?.content_updated_at,draft_version:doc?.draft_version};
  }
  check(writeAllowed && ctx.write,'write_disabled');
  await unchangedAccount(ctx);
  check(Date.now()<plan.expires,'preview_expired');
  try {
    const saved=await commit(ctx,ref,doc,body,summary);
    return {...ref,...saved,dry_run:false,verified:true};
  } catch(error) {
    if(creating && ref.doc_id) return {...ref,verified:false,created:true,error:'create_unconfirmed',
      ...(['upload_unavailable','upload_unconfirmed','upload_address','upload_rejected','version_conflict'].includes(error.message) && {reason:error.message})};
    if(['upload_unavailable','upload_unconfirmed','upload_address','upload_rejected','csrf_unavailable','version_conflict','forbidden','login_required','rate_limited'].includes(error.message)) throw error;
    throw Error(creating?'create_unconfirmed':'update_unconfirmed');
  }
}
