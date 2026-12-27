import {check} from './framework.mjs';
import {catalog,checkParent,placement,consume,digest,edit,preview,revisionOf,
  synchronized,unchangedAccount} from './yuque-common.mjs';

const atParent=(node,parent)=>(node.parent_uuid||null)===(parent||null);
const sameDoc=(node,ref)=>node.type==='DOC' && node.doc_id===ref.doc_id && node.url===ref.slug;

async function recycle(ctx,ref,previous) {
  const {data}=await ctx.get('books/'+ref.book_id+'/recycles',{limit:50,offset:0});
  const rows=Array.isArray(data)?data:data?.data??data?.items;
  check(Array.isArray(rows),'invalid_recycle');
  const snapshot=row=>row.params?.doc??row.doc??row.subject??row.target;
  const matches=rows.filter(row=>(row.target_type??row.subject_type)==='Doc' &&
    (snapshot(row)?.id??row.target_id)===ref.doc_id &&
    (ref.recycle_id===undefined || row.id===ref.recycle_id));
  check(matches.length===1,'invalid_recycle');
  const row=matches[0];
  const doc=snapshot(row);
  const book=row.params?.book??row.book;
  check(Number.isSafeInteger(row.id) && row.id>0 && typeof doc?.title==='string' &&
    doc.title.trim() && (row.target_id??ref.doc_id)===ref.doc_id &&
    (book?.id??ref.book_id)===ref.book_id && (doc.book_id??ref.book_id)===ref.book_id &&
    (doc.slug??ref.slug)===ref.slug && (doc.user_id??ctx.owner)===ctx.owner &&
    (doc.public??0)===0,'invalid_recycle');

  // A receipt can supply missing fields, never override a conflicting server value.
  const complete=doc.user_id===ctx.owner && doc.public===0 && doc.slug===ref.slug &&
    (doc.book_id??book?.id)===ref.book_id;
  if(!complete) {
    const expected=await digest([ctx.account,ref.book_id,ref.doc_id,ref.slug,doc.title,0]);
    check(previous ? previous.title===doc.title : ctx.writeContext===expected,'invalid_recycle');
  }
  return {doc:{...doc,public:0},recycle_id:row.id};
}

async function verifyContent(ctx,ref,expected) {
  const doc=await edit(ctx,ref);
  check(doc.title===expected.title && doc.public===0 && doc.status===1 &&
    synchronized(doc) && typeof doc.body_asl==='string','operation_unconfirmed');
  if(expected.body_asl!=null) check(doc.body_asl===expected.body_asl,'operation_unconfirmed');
  return doc;
}

async function apply(ctx,doc,nodes,node,recycleId) {
  const {args,tool,write}=ctx;
  const {book_id,doc_id,parent_uuid,title}=args;
  const ids=String(doc_id);
  switch(tool) {
    case 'rename_doc': {
      await write('PUT','docs/'+doc_id+'/meta',{title});
      const saved=await verifyContent(ctx,args,{...doc,title});
      check(saved.body===doc.body,'operation_unconfirmed');
      return {title};
    }
    case 'copy_doc': {
      const {data}=await write('POST','docs/copy',{book_id,ids:[doc_id],target_book_id:book_id,
        insert_to_catalog:true,...(parent_uuid && {target_node_uuid:parent_uuid,action:'appendChild'})});
      const copy=data?.docs?.[0];
      check(data?.docs?.length===1 && Number.isSafeInteger(copy?.id) && copy.id>0 && copy.id!==doc_id &&
        typeof copy.slug==='string' && /^[a-zA-Z0-9_-]+$/.test(copy.slug) && copy.slug!==args.slug &&
        !nodes.some(n=>n.doc_id===copy.id),'operation_unconfirmed');
      const ref={book_id,doc_id:copy.id,slug:copy.slug};
      await verifyContent(ctx,ref,{title:copy.title,body_asl:doc.body_asl});
      check((await catalog(ctx)).some(n=>sameDoc(n,ref) && atParent(n,parent_uuid)),'operation_unconfirmed');
      return {...ref,title:copy.title,url:ctx.base+'/'+copy.slug,source_doc_id:doc_id};
    }
    case 'delete_doc': {
      const {data}=await write('DELETE','docs',{book_id,ids});
      const idsReturned=data?.recycle_ids;
      check(!data?.ignored?.length && (!idsReturned || idsReturned.length===1),'operation_unconfirmed');
      const receipt=await recycle(ctx,{...args,recycle_id:idsReturned?Number(idsReturned[0]):undefined},doc);
      check(receipt.doc.title===doc.title &&
        !(await catalog(ctx)).some(n=>n.doc_id===doc_id),'operation_unconfirmed');
      return {recycle_id:receipt.recycle_id};
    }
    case 'restore_doc': {
      const id=recycleId;
      await write('PUT','books/'+book_id+'/recycles/'+id+'/restore',{insert_to_catalog:true});
      await verifyContent(ctx,args,doc);
      check((await catalog(ctx)).filter(n=>sameDoc(n,args)).length===1,'operation_unconfirmed');
      return {recycle_id:id};
    }
    case 'move_doc':
    case 'create_directory': {
      const creating=tool==='create_directory';
      const payload={book_id,format:'list',action:'append',...placement(parent_uuid),
        ...(creating?{title,type:'TITLE',visible:1}:{node_uuid:node.uuid})};
      if(!creating && !parent_uuid) {
        const lastRoot=nodes.findLast(n=>!n.parent_uuid);
        check(lastRoot,'invalid_parent');
        Object.assign(payload,{action:'moveAfter',target_uuid:lastRoot.uuid});
      }
      await write('PUT','catalog_nodes',payload);
      const after=await catalog(ctx);
      const found=after.filter(n=>atParent(n,parent_uuid) && (creating?
        n.type==='TITLE' && n.title===title && !nodes.some(old=>old.uuid===n.uuid):
        n.uuid===node.uuid && sameDoc(n,args)));
      check(found.length===1,'operation_unconfirmed');
      return {uuid:found[0].uuid,parent_uuid:parent_uuid??null};
    }
    default: throw Error('bad_request');
  }
}

export async function manage(ctx) {
  const {tool,args,book,account,base,writeAllowed}=ctx;
  const {book_id,doc_id,slug,parent_uuid,title}=args;
  ctx.owner=await ctx.user();
  check(book.user_id===ctx.owner,'out_of_scope');
  check(book.public===0,'private_book_required');
  if(title) check(title.trim()===title && !/[\u0000-\u001f\u200b\ud800-\udfff]/u.test(title),'bad_request');
  const nodes=await catalog(ctx);
  checkParent(nodes,parent_uuid);
  let doc,node;
  let recycle_id=args.recycle_id;
  if(tool==='create_directory') {
    check(!nodes.some(n=>atParent(n,parent_uuid) && n.title===title),'duplicate_title');
  } else if(tool==='restore_doc') {
    check(!nodes.some(n=>n.doc_id===doc_id),'invalid_recycle');
    ({doc,recycle_id}=await recycle(ctx,args));
  } else {
    doc=await edit(ctx,args);
    check(doc.public===0 && doc.status===1 && typeof doc.body_asl==='string' &&
      typeof doc.body==='string' && Number.isSafeInteger(doc.draft_version),'out_of_scope');
    check(synchronized(doc),'draft_conflict');
    if(tool==='rename_doc') check(doc.title!==title,'no_change');
    if(['move_doc','delete_doc','copy_doc'].includes(tool)) {
      const matches=nodes.filter(n=>n.doc_id===doc_id);
      check(matches.length===1 && sameDoc(matches[0],args),'out_of_scope');
      node=matches[0];
      check(!nodes.some(n=>n.parent_uuid===node.uuid),'has_children');
      if(tool==='move_doc') check(!atParent(node,parent_uuid),'no_change');
    }
  }
  const intent=await digest([tool,account,ctx.owner,base,book_id,doc_id,slug,parent_uuid,title,recycle_id]);
  const revision=await digest([nodes,doc && await revisionOf(doc)]);
  const ref={operation:tool,book_id,doc_id,slug,title:doc?.title??title,public:doc?.public,
    url:slug && base+'/'+slug,parent_uuid:parent_uuid??null,recycle_id};
  if(args.dry_run!==false) return {...ref,dry_run:true,write_enabled:writeAllowed,expires_in:300,
    preview_id:preview(intent,revision,slug),new_title:doc && title,previous_parent_uuid:node?.parent_uuid};
  check(writeAllowed && ctx.write,'write_disabled');
  const plan=consume(args.preview_id,intent,revision);
  await unchangedAccount(ctx);
  check(Date.now()<plan.expires,'preview_expired');
  try {
    const result=await apply(ctx,doc,nodes,node,recycle_id);
    return {...ref,...result,verified:true,dry_run:false};
  } catch {
    throw Error('operation_unconfirmed');
  }
}
