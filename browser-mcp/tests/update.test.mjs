import {test} from 'node:test';
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {read} from '../extension/registry.mjs';
import {compose} from '../extension/yuque-lake.mjs';
globalThis.crypto ??= webcrypto;

const create={book_id:7,title:'测试',text:'原文 & <b>\n第二行'};
const input={book_id:7,doc_id:5,slug:'item',text:'结论：完成'};
const rich='<p><strong>粗体</strong> <em>斜体</em></p><card name="image" value="secret"></card><p>状态 &amp; 内容</p>';
function fixture() {
  const book={id:7,user_id:42,name:'Book',slug:'demo',public:0,items_count:1};
  const doc={id:5,user_id:42,book_id:7,slug:'item',title:'Example',content_updated_at:'v1',
    content:rich,body_asl:rich,body_draft_asl:rich,format:'lake',draft_version:1,status:1,public:0,
    body:'<div class="lake-content">'+rich+'</div>'};
  doc.body_draft=doc.body;
  const state={doc,book,me:{id:42,login:'me'},docs:[doc],writes:[],cookies:0};
  globalThis.chrome={cookies:{get:async query=>{
    assert.deepEqual(query,{url:'https://www.yuque.com/',name:'yuque_ctoken'});
    state.cookies++;
    return state.noCookie ? null : {value:'csrf-test'};
  }}};
  globalThis.fetch=async (url,options)=>{
    assert.equal(url.origin,'https://www.yuque.com');
    assert.equal(options.credentials,'include');
    assert.equal(options.redirect,'manual');
    const path=url.pathname;
    const json=data=>Response.json({data});
    if(options.method==='GET') {
      assert.equal(options.headers['x-csrf-token'],undefined);
      assert.equal(options.body,undefined);
      if(state.readDenied && state.writes.length) return new Response(null,{status:403});
      if(path==='/api/mine') return json(state.me);
      if(path==='/api/mine/book_stacks') return json([{books:[book]}]);
      if(path==='/api/docs') return json(state.docs);
      if(path==='/api/catalog_nodes') return json(state.docs.map(d=>({type:'DOC',doc_id:d.id,url:d.slug})));
      const d=state.docs.find(d=>path==='/api/docs/'+d.slug);
      assert.ok(d);
      assert.equal(url.searchParams.get('book_id'),'7');
      return json(d);
    }
    assert.equal(options.headers['x-csrf-token'],'csrf-test');
    const payload=JSON.parse(options.body);
    state.writes.push([options.method,path,payload]);
    if(state.deny) return new Response(null,{status:409});
    if(options.method==='POST') {
      assert.equal(path,'/api/docs');
      assert.equal(payload.public,0);
      assert.equal(payload.insert_to_catalog,true);
      const created={...payload,user_id:42,id:9,draft_version:0,body:'',body_asl:'',body_draft_asl:'',body_draft:''};
      if(state.nonempty) created.draft_version=1;
      state.docs.push(created);
      if(state.lostCreate) throw Error('lost');
      return json(created);
    }
    const d=state.docs.find(d=>path==='/api/docs/'+d.id+'/content');
    assert.equal(options.method,'PUT');
    assert.equal(payload.draft_version,d.draft_version);
    assert.equal(payload.save_type,'user');
    if(state.lost) throw Error('offline');
    d.body=d.body_draft=payload.body_html;
    d.body_asl=d.body_draft_asl=d.content=payload.body_asl;
    d.content_updated_at='v2';
    d.status=1;
    d.draft_version++;
    if(state.missingVersion) delete d.draft_version;
    if(state.damage) d.body=d.body_draft=d.body.replace('<strong>','');
    return json(d);
  };
  state.run=(args,options={})=>read({adapter:'yuque',tool:args.title?'create_doc':'update_doc',
    args,owner:'me',writeAllowed:true,...options});
  state.plan=async(args=input)=>{
    const result=await state.run(args);
    assert.equal(result.error,undefined);
    assert.equal(result.data.dry_run,true);
    assert.ok(!JSON.stringify(result).includes('secret'));
    return {...args,dry_run:false,preview_id:result.data.preview_id};
  };
  return state;
}

test('create uses a private POST, versioned PUT and directory check, never creates twice',async()=>{
  const s=fixture();
  const args=await s.plan(create);
  assert.equal(s.cookies,0);
  const saved=await s.run(args);
  assert.equal(saved.data.verified,true);
  assert.equal(saved.data.doc_id,9);
  assert.equal(saved.data.public,0);
  assert.match(s.docs[1].content,/原文 &amp; &lt;b&gt;/);
  assert.ok((await s.run(args)).error);
  assert.equal((await s.run(create)).error,'duplicate_title');
  assert.deepEqual(s.writes.map(x=>x[0]),['POST','PUT']);
});

test('existing draft, conflicting versions, switched account or public book block writes',async()=>{
  const s=fixture();
  const saved=await s.plan();
  assert.equal((await s.run(saved,{owner:'other'})).error,'account_changed');
  assert.equal((await s.run(saved,{writeAllowed:false})).error,'write_disabled');
  assert.equal((await s.run({...saved,text:'other'})).error,'preview_expired');
  s.doc.body_draft_asl='other';
  assert.equal((await s.run(saved)).error,'draft_conflict');
  s.doc.body_draft_asl=rich;
  s.doc.draft_version++;
  assert.equal((await s.run(saved)).error,'version_conflict');
  s.book.public=1;
  assert.equal((await s.run(create)).error,'private_book_required');
  s.book.user_id=7;
  assert.equal((await s.run(input)).error,'out_of_scope');
  assert.equal(s.cookies,0);
  assert.equal(s.writes.length,0);
});

test('append, then replace a unique string, preserve other markup and reject replay',async()=>{
  const s=fixture();
  const args=await s.plan();
  assert.equal(s.cookies,0);
  assert.equal((await s.run(args)).data.verified,true);
  assert.ok(s.doc.content.startsWith(rich));
  const change=await s.plan({...input,old_text:'状态 & 内容',text:'替换 <正文>'});
  assert.equal((await s.run(change)).data.verified,true);
  assert.ok(s.doc.content.startsWith(rich.replace('状态 &amp; 内容','替换 &lt;正文&gt;')));
  assert.equal((await s.run(change)).error,'preview_expired');
  assert.equal(s.writes.length,2);
});

test('bad targets, arbitrary URLs and unsupported inputs never submit',async()=>{
  const s=fixture();
  for(const [arg,code] of [[{dry_run:false},'bad_request'],[{doc_id:6},'out_of_scope'],
    [{url:'https://example.org'},'bad_request'],[{old_text:'secret'},'text_not_found'],
    [{text:'内容'},'no_change'],[{text:'a\n\nb'},'bad_request']]) {
    assert.equal((await s.run({...input,...arg})).error,code);
  }
  s.doc.format='html';
  assert.equal((await s.run(input)).error,'unsupported_format');
  assert.equal(s.writes.length,0);
});

test('partial creation and lost replies never trigger a second write',async()=>{
  for(const mode of ['lost','lostCreate','nonempty']) {
    const s=fixture();
    const args=await s.plan(create);
    s[mode]=true;
    const result=await s.run(args);
    if(mode!=='lostCreate') {
      assert.equal(result.data.created,true);
      assert.equal(result.data.verified,false);
      assert.equal(result.data.doc_id,9);
    } else assert.equal(result.error,'create_unconfirmed');
    assert.equal((await s.run(create)).error,'duplicate_title');
    assert.equal(s.writes.filter(x=>x[0]==='POST').length,1);
    if(mode==='nonempty') assert.equal(s.writes.length,1);
  }
});

test('missing CSRF, conflict, lost response and changed markup fail closed',async()=>{
  for(const [mode,code] of [['noCookie','csrf_unavailable'],['deny','version_conflict'],
    ['lost','update_unconfirmed'],['damage','update_unconfirmed'],['readDenied','update_unconfirmed'],
    ['missingVersion','update_unconfirmed']]) {
    const s=fixture();
    const args=await s.plan();
    s[mode]=true;
    assert.equal((await s.run(args)).error,code);
    assert.equal(s.writes.length,mode==='noCookie'?0:1);
  }
});

test('replacement preserves entities and skips nested card contents',()=>{
  const body='<div data-card-name="media"><div>link</div>protected</div><p>&amp; &#123; &lt;</p>';
  for(const old_text of ['amp','#12','protected','lt;']) {
    assert.throws(()=>compose({body,body_asl:body},{...input,old_text}),/text_not_found/);
  }
  const change=compose({body,body_asl:body},{text:'<div>',old_text:'&'});
  assert.equal(change.body_asl,body.replace('&amp;','&lt;div&gt;'));
});

test('append compares paragraph boundaries and rejects repeated multiline text',()=>{
  const first=compose(null,{text:'ab'});
  const asDoc=({body_asl,body_html})=>({body_asl,body:body_html});
  const second=compose(asDoc(first),{text:'a\nb'});
  assert.throws(()=>compose(asDoc(second),{text:'a\nb'}),/no_change/);
});

test('incomplete title list or missing visibility blocks the preview',async()=>{
  const s=fixture();
  s.book.items_count=2;
  assert.equal((await s.run(create)).error,'invalid_response');
  delete s.doc.public;
  assert.equal((await s.run(input)).error,'unsupported_format');
  assert.equal(s.writes.length,0);
});

test('expired preview and ambiguous original cannot be submitted',async()=>{
  const s=fixture();
  const args=await s.plan();
  const now=Date.now;
  try {
    Date.now=()=>now()+301000;
    assert.equal((await s.run(args)).error,'preview_expired');
  } finally {Date.now=now;}
  const twice={body_asl:rich+rich,body:rich+rich};
  assert.throws(()=>compose(twice,{...input,old_text:'粗体'}),/ambiguous_text/);
  assert.equal(s.writes.length,0);
});
