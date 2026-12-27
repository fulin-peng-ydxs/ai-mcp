import {check} from './framework.mjs';
import {catalog,checkParent,placement,change,checkName,digest,edit,privateBook,privateDoc,revisionOf,
  synchronized} from './yuque-common.mjs';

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
  const {tool,args,base}=ctx;
  const {doc_id,slug,parent_uuid,title}=args;
  const identity=privateBook(ctx);
  if(title) checkName(title);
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
    doc=await privateDoc(ctx);
    if(tool==='rename_doc') check(doc.title!==title,'no_change');
    if(['move_doc','delete_doc','copy_doc'].includes(tool)) {
      const matches=nodes.filter(n=>n.doc_id===doc_id);
      check(matches.length===1 && sameDoc(matches[0],args),'out_of_scope');
      node=matches[0];
      check(!nodes.some(n=>n.parent_uuid===node.uuid),'has_children');
      if(tool==='move_doc') check(!atParent(node,parent_uuid),'no_change');
    }
  }
  if(recycle_id) ctx={...ctx,args:{...args,recycle_id}};
  const snapshot=[identity,nodes,doc && await revisionOf(doc)];
  const summary={title:doc?.title??title,public:doc?.public,url:slug && base+'/'+slug,
    parent_uuid:parent_uuid??null,recycle_id,new_title:doc && title,previous_parent_uuid:node?.parent_uuid};
  return change(ctx,snapshot,summary,()=>apply(ctx,doc,nodes,node,recycle_id));
}

export async function transfer(ctx) {
  const {args,tool}=ctx;
  const {book_id,doc_id,target_book_id,parent_uuid}=args;
  const target=ctx.books.get(target_book_id)?.book;
  check(target && target_book_id!==book_id,'out_of_scope');
  const scope=[privateBook(ctx),privateBook(ctx,target)];
  const destination={...ctx,book:target};
  const source=await catalog(ctx),nodes=await catalog(destination);
  checkParent(nodes,parent_uuid);
  const matches=source.filter(n=>n.doc_id===doc_id);
  check(matches.length===1 && matches[0].type==='DOC' && matches[0].url===args.slug &&
    !nodes.some(n=>n.doc_id===doc_id),'out_of_scope');
  check(!source.some(n=>n.parent_uuid===matches[0].uuid),'has_children');
  const doc=await privateDoc(ctx),moving=tool==='move_doc_to_book';
  const rev=await revisionOf(doc);
  return change(ctx,[scope,source,nodes,rev],{title:doc.title,target_book_name:target.name},async()=>{
    const {data}=await ctx.write('POST',moving?'docs/move':'docs/copy',{
      book_id,ids:[doc_id],target_book_id,insert_to_catalog:true,
      ...(parent_uuid && {target_node_uuid:parent_uuid,action:'appendChild'})});
    const id=moving?doc_id:data?.docs?.[0]?.id;
    check(Number.isSafeInteger(id) && id>0 && (moving || (id!==doc_id && data.docs.length===1)) &&
      !nodes.some(n=>n.doc_id===id));
    const found=(await catalog(destination)).filter(n=>n.doc_id===id);
    const item=found[0];
    check(found.length===1 && item.type==='DOC' && (item.parent_uuid||null)===(parent_uuid??null) &&
      typeof item.url==='string' && /^[a-zA-Z0-9_-]{1,160}$/.test(item.url));
    const ref={book_id:target_book_id,doc_id:id,slug:item.url};
    const saved=await edit(destination,ref);
    check(saved.public===0 && saved.status===1 && synchronized(saved) && saved.body_asl===doc.body_asl &&
      saved.title===(moving?doc.title:data.docs[0].title));
    if(moving) check(!(await catalog(ctx)).some(n=>n.doc_id===doc_id));
    else check(await revisionOf(await privateDoc(ctx))===rev);
    return {...ref,source_book_id:book_id,source_doc_id:doc_id,title:saved.title,
      url:'https://www.yuque.com/'+ctx.account+'/'+target.slug+'/'+item.url};
  });
}
