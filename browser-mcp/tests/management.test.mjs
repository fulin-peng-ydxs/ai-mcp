import {test} from 'node:test';
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {read} from '../extension/registry.mjs';
import {compose} from '../extension/yuque-lake.mjs';
import {readSection} from '../extension/yuque-sections.mjs';
globalThis.crypto??=webcrypto;

const ref={book_id:7,doc_id:8,slug:'doc'};
function setup() {
  const book={id:7,name:'book',slug:'book',public:0,user_id:42};
  const original='<h2 id="a">dup</h2><table><tr><td><h2 id="nested">x</h2></td></tr></table>'+
    '<h3 id="b">child</h3><p>body</p><h2 id="c">dup</h2><p>last</p>';
  const html='<div class="lake-content">'+original+'</div>';
  const doc={id:8,slug:'doc',title:'origin',format:'lake',public:0,user_id:42,book_id:7,
    status:1,body_asl:original,body_draft_asl:original,body:html,body_draft:html,
    content_updated_at:'2026',draft_version:8};
  const parent={uuid:'folder',type:'TITLE',title:'folder'};
  const node={uuid:'node',type:'DOC',doc_id:8,url:'doc',title:'origin'};
  const nodes=[node,parent],writes=[],bin=[];
  const state={doc,nodes,writes,bin};
  const reply=data=>Response.json({data});
  globalThis.chrome={cookies:{get:async()=>({value:'csrf'})}};
  globalThis.fetch=async(url,opts)=>{
    const path=url.pathname.slice(5);
    if(opts.method==='GET') {
      if(path==='mine') return reply({login:'me',id:42});
      if(path==='mine/book_stacks') return reply([{books:[book]}]);
      if(path==='catalog_nodes') return reply(nodes);
      if(path==='books/7/recycles') return reply({data:bin,total:bin.length});
      if(path==='docs/doc') return reply({...doc,content:doc.body_asl});
      if(path==='docs/copy') return reply(state.copy);
      throw Error(path);
    }
    const payload=JSON.parse(opts.body);
    writes.push([opts.method,path,payload]);
    if(state.ignore) return reply({});
    if(path==='docs/8/meta') doc.title=payload.title;
    if(path==='catalog_nodes') {
      const item=payload.node_uuid===node.uuid?node:{uuid:'new',type:payload.type,title:payload.title};
      if(!payload.node_uuid) nodes.push(item);
      item.parent_uuid=payload.action==='moveAfter'?'':payload.target_uuid;
    }
    if(path==='docs/copy') {
      state.copy={...doc,id:9,slug:'copy',title:'copy'};
      nodes.push({...node,uuid:'copyNode',url:'copy',doc_id:9,parent_uuid:payload.target_node_uuid});
      return reply({docs:[state.copy]});
    }
    if(path==='docs') {
      nodes.shift();
      bin.push({id:22,target_type:'Doc',target_id:8,params:{book:{id:7},doc:{...doc}}});
      return reply({deleted:[{id:8}],recycle_ids:['22']});
    }
    if(bin.length && path==='books/7/recycles/'+bin[0].id+'/restore') {bin.pop();nodes.push(node);}
    return reply({});
  };
  state.run=(tool,args,writeAllowed=true)=>read({adapter:'yuque',tool,args,owner:'me',writeAllowed});
  state.submit=async(tool,args)=>{
    const count=writes.length;
    const plan=await state.run(tool,args);
    assert.ok(plan.data?.dry_run,plan.error);
    assert.equal(writes.length,count);
    const call={...args,preview_id:plan.data.preview_id,dry_run:false};
    const response=await state.run(tool,call);
    assert.ok(response.data?.verified,response.error);
    assert.equal(writes.length,count+1);
    return response.data;
  };
  return state;
}

test('section boundaries include descendants, ignore nested headings and preserve siblings',async()=>{
  const s=setup(),before=s.doc.body_asl;
  const section=readSection(before,'a');
  assert.ok(section.includes('child') && !section.includes('last'));
  assert.throws(()=>readSection(before,'nested'),/invalid_section/);
  const args={section_id:'a',section_action:'delete'};
  assert.throws(()=>compose(s.doc,args),/has_children/);
  const deleted=compose(s.doc,{...args,include_subsections:true});
  assert.equal(deleted.body_asl,before.slice(section.length));
  assert.equal(deleted.body_html,'<div class="lake-content">'+deleted.body_asl+'</div>');
  for(const action of ['insert_before','insert_after','append','replace']) {
    const body=compose(s.doc,{section_id:'b',section_action:action,text:'new'});
    assert.equal(body.body_html,'<div class="lake-content">'+body.body_asl.replace(/ data-lake-id="[^"]+"/g,'').replace(/(<p id="[^"]+")>/g,'$1 class="ne-p">')+'</div>');
    assert.equal(body.body_asl.includes('body'),action!=='replace');
    assert.equal(body.body_asl.indexOf('new')<body.body_asl.indexOf('child'),action==='insert_before');
    assert.equal(readSection(body.body_asl,'c'),readSection(before,'c'));
  }
  s.doc.body=s.doc.body.replace('id="a"','id="z"');
  assert.throws(()=>compose(s.doc,{...args,include_subsections:true}),/invalid_section/);
  assert.equal((await s.run('update_doc',{...ref,...args,text:'inconsistent'})).error,'bad_request');
});

test('directory, move, rename and copy verify results in the same private book',async()=>{
  const s=setup();
  assert.equal((await s.submit('create_directory',{book_id:7,title:'new'})).uuid,'new');
  assert.equal((await s.submit('move_doc',{...ref,parent_uuid:'folder'})).uuid,'node');
  assert.equal((await s.submit('rename_doc',{...ref,title:'changed'})).title,'changed');
  assert.equal((await s.submit('copy_doc',ref)).doc_id,9);
  assert.deepEqual(s.writes.map(([method,path])=>[method,path]),[
    ['PUT','catalog_nodes'],['PUT','catalog_nodes'],['PUT','docs/8/meta'],['POST','docs/copy']]);
  assert.deepEqual(s.writes[3][2].ids,[8]);
});

test('only soft delete one document and restore its exact recycle identity',async()=>{
  const s=setup();
  const deleted=await s.submit('delete_doc',ref);
  assert.equal(deleted.recycle_id,22);
  assert.deepEqual(s.writes[0],['DELETE','docs',{book_id:7,ids:'8'}]);
  const args={...ref,recycle_id:22};
  for(const other of [{recycle_id:23},{slug:'wrong'},{doc_id:1}])
    assert.equal((await s.run('restore_doc',{...args,...other})).error,'invalid_recycle');
  assert.equal((await s.run('restore_doc',ref)).data.recycle_id,22);
  await s.submit('restore_doc',args);
  assert.deepEqual(s.writes[1],['PUT','books/7/recycles/22/restore',{insert_to_catalog:true}]);
});

test('scope, readback, permission, preview substitution and catalog drift fail closed',async()=>{
  const s=setup(),args={...ref,title:'test'};
  const plan=await s.run('rename_doc',args);
  const submit={...args,dry_run:false,preview_id:plan.data.preview_id};
  assert.equal((await s.run('rename_doc',submit,false)).error,'write_disabled');
  assert.equal((await s.run('rename_doc',{...submit,title:'other'})).error,'preview_expired');
  assert.equal((await s.run('move_doc',{...ref,parent_uuid:'node'})).error,'invalid_parent');
  s.nodes.push({uuid:'child',parent_uuid:'node'});
  assert.equal((await s.run('delete_doc',ref)).error,'has_children');
  assert.equal((await s.run('rename_doc',submit)).error,'version_conflict');
  assert.equal(s.writes.length,0);
  s.ignore=true;
  submit.preview_id=(await s.run('rename_doc',args)).data.preview_id;
  assert.equal((await s.run('rename_doc',submit)).error,'operation_unconfirmed');
  assert.equal((await s.run('rename_doc',submit)).error,'preview_expired');
  s.doc.public=1;
  assert.equal((await s.run('delete_doc',ref)).error,'out_of_scope');
});

test('restore without a receipt requires one matching private document and binds its recycle ID',async()=>{
  const s=setup();
  await s.submit('delete_doc',ref);
  const row=s.bin[0];
  const {preview_id}= (await s.run('restore_doc',ref)).data;
  s.bin.push({...row,id:23});
  assert.equal((await s.run('restore_doc',ref)).error,'invalid_recycle');
  s.bin.pop();
  for(const fields of [{public:1},{user_id:5},{slug:'other'},{book_id:9}]) {
    const original=row.params.doc;
    row.params.doc={...original,...fields};
    assert.equal((await s.run('restore_doc',ref)).error,'invalid_recycle');
    row.params.doc=original;
  }
  row.id=32;
  assert.equal((await s.run('restore_doc',{...ref,dry_run:false,preview_id})).error,'preview_expired');
  assert.equal(s.writes.length,1);
  await s.submit('restore_doc',ref);
});

test('move identifies the source with node_uuid, moving to root uses a root sibling',async()=>{
  const s=setup();
  await s.submit('move_doc',{...ref,parent_uuid:'folder'});
  assert.deepEqual(s.writes[0][2],{book_id:7,format:'list',node_uuid:'node',target_uuid:'folder',action:'appendChild'});
  await s.submit('move_doc',ref);
  assert.deepEqual(s.writes[1][2],{book_id:7,format:'list',node_uuid:'node',target_uuid:'folder',action:'moveAfter'});
});

test('partial recycle snapshots require the matching owner, title, slug, book and document receipt',async()=>{
  const s=setup();
  await s.submit('delete_doc',ref);
  const row=s.bin[0];
  row.params.doc={id:8,title:'origin'};
  const {digest}=await import('../extension/yuque-common.mjs');
  const writeContext=await digest(['me',7,8,'doc','origin',0]);
  const run=(args,proof)=>read({adapter:'yuque',tool:'restore_doc',args,owner:'me',writeAllowed:true,writeContext:proof});
  assert.equal((await run(ref)).error,'invalid_recycle');
  assert.equal((await run({...ref,slug:'different'},writeContext)).error,'invalid_recycle');
  row.params.doc.public=1;
  assert.equal((await run(ref,writeContext)).error,'invalid_recycle');
  delete row.params.doc.public;
  const {preview_id}=(await run(ref,writeContext)).data;
  assert.equal((await run({...ref,dry_run:false,preview_id},writeContext)).data.verified,true);
});
