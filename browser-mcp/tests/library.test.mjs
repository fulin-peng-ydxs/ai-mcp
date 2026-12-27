import {test} from 'node:test';
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {read} from '../extension/registry.mjs';
globalThis.crypto??=webcrypto;

const ref={book_id:1,doc_id:11,slug:'doc'};
const folder=(uuid,parent_uuid)=>({type:'TITLE',uuid,title:uuid,parent_uuid});
function fixture() {
  const a={id:1,name:'A',public:0,user_id:42,slug:'a',items_count:1};
  const b={...a,id:2,name:'B',slug:'b',items_count:0};
  const groups=[{id:7,name:'first',books:[a,b]},{id:8,name:'second',books:[]}];
  const doc={id:11,book_id:1,slug:'doc',public:0,user_id:42,status:1,title:'Current',format:'lake',
    body_asl:'<p>now</p>',body_draft_asl:'<p>now</p>',body:'html',body_draft:'html',draft_version:2,
    content_updated_at:'today'};
  const versions=[101,102].map(id=>({id,doc_id:11,title:'Earlier',format:'lake',
    content:'<p>'+id+'</p>',content_html:'<div class="lake-content"><p>'+id+'</p></div>'}));
  const src={type:'DOC',doc_id:11,url:'doc',uuid:'n'};
  const catalogs={1:[src,folder('a'),folder('sub','a'),folder('b')],2:[folder('target')]};
  const writes=[];
  const s={a,b,groups,doc,versions,catalogs,writes};
  const ok=data=>Response.json({data});
  globalThis.chrome={cookies:{get:async()=>({value:'test'})}};
  globalThis.fetch=async(url,opts)=>{
    const path=url.pathname.slice(5),params=url.searchParams;
    if(opts.method==='GET') {
      if(path==='mine') return ok({id:42,login:'tester'});
      if(path==='mine/book_stacks') return ok(groups);
      if(path==='catalog_nodes') return ok(catalogs[params.get('book_id')]);
      if(path==='docs') return Response.json({data:s.unlisted?[doc]:[],meta:{total:-1}});
      if(path==='docs/doc') return ok({...doc,content:doc.body_asl});
      if(path==='docs/new') return ok(s.copied);
      if(path==='doc_versions') return ok(versions.slice(+params.get('offset'),+params.get('offset')+Number(params.get('limit'))));
      if(path.startsWith('doc_versions/')) return ok(versions.find(v=>path.endsWith('/'+v.id)));
      throw Error(path);
    }
    const body=JSON.parse(opts.body);
    writes.push([opts.method,path,body]);
    if(s.ignore) return ok({});
    if(path==='books') {
      const created={...body,id:3,items_count:0};
      groups[0].books.push(created);
      catalogs[3]=[];
      return ok(created);
    }
    if(path==='books/3') {
      if(opts.method==='DELETE') groups[0].books.pop();
      else groups[0].books.at(-1).name=body.name;
    }
    if(path==='mine/book_stack') {
      groups.unshift({id:9,name:'new',books:[]});
      return ok(groups[0]);
    }
    if(path==='book_stacks/9') {
      if(opts.method==='DELETE') groups.splice(groups.findIndex(g=>g.id===9),1);
      else groups[0].name=body.name;
    }
    if(path==='book_stacks/9/sort') groups.splice(body.target_rank,0,groups.shift());
    if(path==='mine/book_stack/move') {
      const books=groups.flatMap(g=>g.books);
      for(const role of ['source','target']) {
        const g=groups.find(g=>g.id===body[role+'StackId']);
        g.books=body[role+'BookIds'].map(id=>books.find(book=>book.id===id));
      }
    }
    if(path==='catalog_nodes') {
      const nodes=catalogs[body.book_id];
      const i=nodes.findIndex(n=>n.uuid===body.node_uuid);
      if(body.action==='edit') nodes[i].title=body.title;
      else if(body.action==='appendChild') nodes[i].parent_uuid=body.target_uuid;
      else if(body.action==='remove') nodes.splice(i,1);
      else {
        const [n]=nodes.splice(i,1);
        const target=nodes.findIndex(n=>n.uuid===body.target_uuid);
        nodes.splice(target+Number(body.action==='moveAfter'),0,n);
        n.parent_uuid=nodes[target]?.parent_uuid;
      }
    }
    if(['docs/move','docs/copy'].includes(path)) {
      const moving=path==='docs/move';
      if(moving) catalogs[1].shift();
      s.copied={...doc,book_id:body.target_book_id,id:moving?11:12,slug:'new'};
      catalogs[2].push({...src,uuid:'new',doc_id:s.copied.id,url:'new',parent_uuid:body.target_node_uuid});
      if(s.corrupt) s.copied.body_asl='wrong';
      return ok({docs:[s.copied]});
    }
    if(path==='docs/11/content') {
      doc.body=doc.body_draft=body.body_html;
      doc.body_asl=doc.body_draft_asl=body.body_asl;
      doc.draft_version++;
      return ok(doc);
    }
    return ok({});
  };
  s.run=(tool,args,writeAllowed=true)=>read({adapter:'yuque',owner:'tester',tool,args,writeAllowed});
  s.plan=async(tool,args)=>{
    const count=writes.length;
    const result=await s.run(tool,args);
    assert.equal(result.data?.dry_run,true,result.error);
    assert.equal(count,writes.length);
    return {...args,dry_run:false,preview_id:result.data.preview_id};
  };
  s.submit=async(tool,args)=>{
    const result=await s.run(tool,await s.plan(tool,args));
    assert.equal(result.data?.verified,true,tool+' '+result.error);
    return result.data;
  };
  return s;
}

test('personal group order, membership and private book lifecycle',async()=>{
  const s=fixture();
  assert.equal((await s.run('list_groups',{})).data.groups[1].position,2);
  const {group_id}=await s.submit('create_group',{name:'empty'});
  await s.submit('rename_group',{group_id,name:'new group'});
  await s.submit('sort_group',{group_id,position:2});
  await s.submit('delete_group',{group_id});
  await s.submit('move_book',{book_id:2,group_id:8});
  assert.deepEqual(s.groups[1].books,[s.b]);
  const {book_id}=await s.submit('create_book',{name:'third'});
  await s.submit('rename_book',{book_id,name:'renamed'});
  await s.submit('delete_book',{book_id,expected_name:'renamed'});
  assert.equal(s.groups[0].books.length,1);
});

test('reject nonempty deletion, stale sibling state, forged permission and repeated preview',async()=>{
  const s=fixture();
  assert.equal((await s.run('delete_group',{group_id:7})).error,'has_children');
  const del={book_id:2,expected_name:'B'};
  assert.equal((await s.run('delete_book',del)).error,'has_children');
  s.catalogs[2]=[];
  s.unlisted=true;
  assert.equal((await s.run('delete_book',del)).error,'has_children');
  const p=await s.plan('move_book',{book_id:1,group_id:8});
  assert.equal((await s.run('move_book',p,false)).error,'write_disabled');
  s.groups[0].books.reverse();
  assert.equal((await s.run('move_book',p)).error,'version_conflict');
  assert.equal((await s.run('move_book',p)).error,'preview_expired');
  assert.equal(s.writes.length,0);
});

test('directory operations preserve the subtree and reject cycles or deleting descendants',async()=>{
  const s=fixture(),dir={book_id:1,uuid:'a'};
  assert.equal((await s.run('delete_directory',dir)).error,'has_children');
  assert.equal((await s.run('move_directory',{...dir,parent_uuid:'sub'})).error,'invalid_parent');
  assert.equal((await s.run('sort_directory',{...dir,target_uuid:'sub',position:'before'})).error,'invalid_parent');
  await s.submit('rename_directory',{...dir,title:'renamed'});
  await s.submit('sort_directory',{...dir,target_uuid:'b',position:'after'});
  await s.submit('move_directory',{...dir,parent_uuid:'b'});
  await s.submit('delete_directory',{...dir,uuid:'sub'});
  assert.equal(s.catalogs[1].find(n=>n.uuid==='a').parent_uuid,'b');
  s.ignore=true;
  const p=await s.plan('delete_directory',dir);
  assert.equal((await s.run('delete_directory',p)).error,'operation_unconfirmed');
});

test('cross-book transfers enforce both book identities, destination parent and content',async()=>{
  const args={...ref,target_book_id:2,parent_uuid:'target'};
  for(const tool of ['copy_doc_to_book','move_doc_to_book']) {
    const s=fixture();
    assert.equal((await s.run(tool,{...args,target_book_id:1})).error,'out_of_scope');
    assert.equal((await s.run(tool,{...args,parent_uuid:'a'})).error,'invalid_parent');
    s.b.public=1;
    assert.equal((await s.run(tool,args)).error,'private_book_required');
    s.b.public=0;
    const plan=await s.plan(tool,args);
    s.catalogs[2].push(folder('extra'));
    assert.equal((await s.run(tool,plan)).error,'version_conflict');
    const result=await s.submit(tool,args);
    assert.equal(result.book_id,2);
    assert.equal(result.doc_id,tool==='copy_doc_to_book'?12:11);
  }
  const s=fixture();
  s.corrupt=true;
  const p=await s.plan('copy_doc_to_book',args);
  assert.equal((await s.run('copy_doc_to_book',p)).error,'operation_unconfirmed');
});

test('history is doc-bound and rollback validates the source, both bodies and the draft',async()=>{
  const s=fixture(),args={...ref,version_id:101};
  const page=(await s.run('list_doc_versions',{...ref,limit:1})).data;
  assert.equal(page.next_offset,1);
  assert.equal((await s.run('get_doc_version',args)).data.content,'<p>101</p>');
  assert.equal((await s.run('diff_doc_versions',{...args,to_version_id:102})).data.after,'<p>102</p>');
  assert.equal((await s.run('diff_doc_versions',args)).data.after,s.doc.body_asl);
  const p=await s.plan('rollback_doc',args);
  s.doc.draft_version++;
  assert.equal((await s.run('rollback_doc',p)).error,'version_conflict');
  s.doc.body_draft='pending';
  assert.equal((await s.run('rollback_doc',args)).error,'draft_conflict');
  s.doc.body_draft=s.doc.body;
  await s.submit('rollback_doc',args);
  assert.equal(s.doc.title,'Current');
  assert.equal(s.doc.body,'<!doctype html>'+s.versions[0].content_html);
  assert.equal(s.writes[0][2].draft_version,3);
  assert.equal((await s.run('rollback_doc',args)).error,'no_change');
  s.versions[0].doc_id=12;
  for(const t of ['get_doc_version','diff_doc_versions','rollback_doc']) {
    assert.equal((await s.run(t,args)).error,'out_of_scope');
  }
  assert.equal(s.writes.length,1);
});
