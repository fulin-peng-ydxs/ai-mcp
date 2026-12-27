import {test} from 'node:test';
import assert from 'node:assert/strict';
import {read} from '../extension/registry.mjs';

const book = {id:7, slug:'demo', name:'Book', items_count:1};
const doc = {id:5, book_id:7, slug:'item', title:'Hello', format:'lake',content:'<p>text</p>'};
const info = {scope:'someone/demo',book};
const mine = {login:'someone', mobile:'private'};
const stacks = [{books:[book], name:'A'}];
const arg = {book_id:7};
const json = (data,meta) => Response.json({data,meta});

function mock(last, account=mine) {
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({url,options});
    if (url.pathname === '/api/mine') return json(account);
    if (url.pathname === '/api/mine/book_stacks') return json(stacks);
    return last;
  };
  return requests;
}

test('six tools, confined requests, no account details in output', async () => {
  const rows = [
    ['health_check',{},null,'mine','logged_in'],
    ['list_books',{},null,'mine/book_stacks','books'],
    ['get_toc',arg,json([{type:'DOC',title:doc.title,uuid:'u',doc_id:5,url:'item'}]),'catalog_nodes','nodes'],
    ['list_docs',arg,json([doc],{total:1}),'docs','docs'],
    ['search_docs',{...arg,q:'中&scope=/+'},json({info,hits:[{_record:doc}],totalHits:1}),'zsearch','hits'],
    ['get_doc',{...arg,slug:'item',doc_id:5},json(doc),'docs/item','content']
  ];
  for (const [tool,args,response,path,key] of rows) {
    const calls = mock(response);
    const answer = await read({adapter:'yuque',tool,args,owner:'someone'});
    assert.equal(answer.error,undefined);
    assert.ok(answer.data[key]);
    assert.ok(!JSON.stringify(answer).includes('private'));
    assert.equal(calls.at(-1).url.pathname,'/api/'+path);
    for (const {url,options} of calls) {
      assert.equal(url.origin,'https://www.yuque.com');
      assert.equal(options.method,'GET');
      assert.equal(options.credentials,'include');
      assert.equal(options.redirect,'manual');
    }
    if (tool==='search_docs') {
      const params = calls.at(-1).url.searchParams;
      assert.deepEqual(params.getAll('scope'),['someone/demo']);
      assert.equal(params.get('q'),args.q);
      assert.equal(params.get('sence'),'modal');
      assert.ok(!('content' in answer.data.hits[0]));
    }
  }
});

test('reject global, mixed, or missing scope including empty results', async () => {
  for (const [scope,hits] of [[{},[]],[{...info,scope:'/someone/demo'},[]],
    [{...info,book:{id:8}},[]],[info,[{_record:doc},{_record:{...doc,book_id:9}}]]]) {
    mock(json({info:scope,hits,totalHits:hits.length}));
    assert.deepEqual(await read({adapter:'yuque',tool:'search_docs',args:{...arg,q:'a'}}),{error:'out_of_scope'});
  }
});

test('identity, membership, paths and doc must match', async () => {
  for (const [args,code] of [[{book_id:9,slug:'item'},'out_of_scope'],
    [{...arg,slug:'../mine'},'bad_request'],[{...arg,slug:'x'},'out_of_scope'],
    [{...arg,slug:'item',doc_id:8},'out_of_scope']]) {
    mock(json(doc));
    assert.deepEqual(await read({adapter:'yuque',tool:'get_doc',args}),{error:code});
  }
  mock(null);
  assert.equal((await read({adapter:'yuque',tool:'list_books',owner:'other'})).error,'account_changed');
  assert.equal((await read({adapter:'yuque',tool:'delete_doc',args:arg})).error,'bad_request');
});

test('login, HTTP failures, invalid JSON and declared totals for empty lists', async () => {
  for (const [r,error] of [[new Response('',{status:401}),'login_required'],
    [new Response('',{status:403}),'forbidden'],[new Response('',{status:429}),'rate_limited'],
    [new Response('<html>'),'login_required'],[new Response('{',{headers:{'content-type':'application/json'}}),'invalid_response']]) {
    mock(r);
    assert.deepEqual(await read({adapter:'yuque',tool:'list_docs',args:arg}),{error});
  }
  for (const total of [0,5]) {
    mock(json([],{total}));
    const reply = await read({adapter:'yuque',tool:'list_docs',args:arg});
    assert.equal(reply.data.reported_total,total);
    assert.equal(reply.data.reported_source,'meta');
  }
});

test('a -1 total uses the shelf estimate and preserves all raw records for counting', async () => {
  for (const docs of [[doc],[],[doc,doc]]) {
    mock(json(docs,{total:-1}));
    const answer = await read({adapter:'yuque',tool:'list_docs',args:arg});
    assert.equal(answer.data.reported_source,'book');
    assert.equal(answer.data.reported_total,1);
    assert.equal(answer.data.docs.length,docs.length);
  }
  mock(json([doc],{total:-2}));
  assert.deepEqual(await read({adapter:'yuque',tool:'list_docs',args:arg}),{error:'invalid_response'});
});

test('missing shelf count is unknown and a mixed book response is rejected before counting',async()=>{
  const uncounted={...book,items_count:undefined};
  const get=async path=>{
    if(path==='mine/book_stacks') return {data:[{books:[uncounted]}]};
    if(path==='docs') return {data:[doc],meta:{total:-1}};
  };
  const {default:yuque}=await import('../extension/adapters/yuque.mjs');
  const data=await yuque.execute({tool:'list_docs',args:arg,account:'someone',get});
  assert.equal(data.reported_total,null);
  assert.equal(data.reported_source,'unknown');
  mock(json([doc,{...doc,book_id:8}],{total:1}));
  assert.deepEqual(await read({adapter:'yuque',tool:'list_docs',args:arg}),{error:'out_of_scope'});
});
