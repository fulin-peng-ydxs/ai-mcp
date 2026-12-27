import {test} from 'node:test';
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {File} from 'node:buffer';
import {read} from '../extension/registry.mjs';
import {compose} from '../extension/yuque-lake.mjs';
import {inspectBlocks} from '../extension/yuque-blocks.mjs';
globalThis.crypto??=webcrypto;

const pixel='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
const blocks=[
  {type:'heading',level:2,text:'Heading <&>'},
  {type:'paragraph',text:'body',bold:true,italic:true},
  {type:'image',data:pixel,alt:'photo " & <b>',width:200},
  {type:'table',rows:[['name','value'],['A','<td>'],['','0']]},
  {type:'code',language:'java',code:'if (a < b) {\n\t// </code> &\n}\n'}
];
const upload=readFileSync(new URL('../extension/yuque-upload.js',import.meta.url),'utf8');
const imageURL='https://cdn.nlark.com/example.png?one=1&two=2';
const target={book_id:7,doc_id:8,slug:'abc'};
const original='<p><strong>original</strong></p><p><span>replace me</span></p>';
const html='<div class="lake-content">'+original+'</div>';

function setup(create=false) {
  const id=create?9:8;
  const book={id:7,items_count:0,public:0,user_id:42,slug:'book',name:'book'};
  const doc={id,book_id:7,slug:'abc',user_id:42,title:'Doc',public:0,format:'lake',
    status:1,draft_version:12,content_updated_at:'v1',body_asl:original,body_draft_asl:original,
    body:html,body_draft:html};
  const s={doc,operations:[],closed:0,opened:0};
  const tab={id:11,active:false,windowId:1};
  const json=data=>Response.json({data});
  const site=async(path,opts)=>{
    assert.equal(opts.credentials,'same-origin');
    assert.equal(opts.redirect,'error');

    const url=new URL(path,'https://www.yuque.com');
    assert.equal(url.pathname,'/api/upload/attach');
    assert.equal(url.searchParams.get('attachable_id'),String(id));
    assert.equal(opts.headers['x-csrf-token'],'test-token');
    assert.equal(opts.method,'POST');
    assert.equal(opts.body.get('file').size,Buffer.from(pixel,'base64').length);
    s.operations.push('upload');
    if(s.concurrent) doc.draft_version++;
    if(s.draft) doc.body_draft+='other';
    if(s.rejected) return new Response(null,{status:400});
    if(s.fail) throw Error('lost');
    return json({url:s.badUrl?'javascript:bad':imageURL.slice(6)});
  };
  let onMessage;
  globalThis.chrome={
    windows:{getLastFocused:async()=>({id:1,type:'normal',incognito:false})},
    cookies:{get:async()=>({value:'test-token'})},
    tabGroups:{update:async(id,opts)=>{
      assert.equal(id,2);
      assert.ok(opts.title.includes('语雀图片上传'));
    }},
    tabs:{
      create:async opts=>{
        assert.deepEqual(opts,{windowId:1,active:false,url:'about:blank'});
        s.opened++;
        return tab;
      },
      group:async opts=>{
        assert.deepEqual(opts.tabIds,[11]);
        return tab.groupId=2;
      },
      get:async id=>{assert.equal(id,11);return tab;},
      remove:async id=>{assert.equal(id,11);s.closed++;},
      update:async(id,opts)=>{
        assert.equal(id,11);
        assert.ok(!opts.active);
        const url=new URL(opts.url);
        assert.equal(url.origin+url.pathname,'https://www.yuque.com/me/book/'+doc.slug);
        tab.url=url.href;
        const window={};
        window.top=window;
        vm.runInNewContext(upload,{
          window,location:url,document:{visibilityState:'hidden'},fetch:site,
          FormData,File,Blob,atob,URLSearchParams,AbortSignal,
          chrome:{runtime:{id:'extension',onMessage:{addListener:fn=>{onMessage=fn;}}}}
        });
        if(s.adopt) tab.active=true;
      },
      sendMessage:async(id,message,options)=>{
        assert.equal(id,11);
        assert.deepEqual(options,{frameId:0});
        return new Promise(resolve=>{
          if(!onMessage(message,{id:'extension'},resolve)) resolve();
        });
      }
    }
  };
  globalThis.fetch=async(url,opts)=>{
    const path=url.pathname;
    if(opts.method==='GET') {
      if(path==='/api/mine') return json({login:'me',id:s.switched && s.opened?21:42});
      if(path==='/api/mine/book_stacks') return json([{books:[book]}]);
      if(path==='/api/docs') return json([]);
      if(path==='/api/catalog_nodes') return json([{type:'TITLE',uuid:'folder'},
        ...(create && !s.operations.length?[]:[{type:'DOC',uuid:'entry',doc_id:id,url:doc.slug,parent_uuid:doc.target_uuid}])]);
      assert.equal(path,'/api/docs/'+doc.slug);
      return json(doc);
    }
    const b=JSON.parse(opts.body);
    s.operations.push(opts.method);
    if(opts.method==='POST'){
      assert.equal(create,true);
      assert.equal(b.public,0);
      Object.assign(doc,b,{body:'',body_asl:'',body_draft:'',body_draft_asl:'',draft_version:0});
    }else{
      assert.equal(path,'/api/docs/'+id+'/content');
      assert.equal(b.draft_version,doc.draft_version);
      doc.body=doc.body_draft=b.body_html;
      doc.body_asl=doc.body_draft_asl=doc.content=b.body_asl;
      doc.draft_version++;
      doc.status=1;
      doc.content_updated_at='v2';
    }
    return json(doc);
  };
  s.run=(args,allow=true)=>read({adapter:'yuque',tool:create?'create_doc':'update_doc',
    owner:'me',writeAllowed:allow,args});
  s.plan=async(extra={})=>{
    const args={...create?{book_id:7,title:'New'}:target,blocks,...extra};
    const r=await s.run(args);
    assert.equal(r.error,undefined);
    assert.equal(r.data.dry_run,true);
    assert.ok(!JSON.stringify(r).includes(pixel));
    assert.ok(!JSON.stringify(r).includes('test-token'));
    assert.equal(s.operations.length,0);
    assert.equal(s.opened,0);
    return {...args,preview_id:r.data.preview_id,dry_run:false};
  };
  return s;
}

for(const create of [true,false]) test('rich '+(create?'create':'append')+' with a background image and exact readback',async()=>{
  const s=setup(create);
  const args=await s.plan();
  assert.equal((await s.run(args,false)).error,'write_disabled');
  const changed=structuredClone(args);
  changed.blocks[2].alt='different';
  assert.equal((await s.run(changed)).error,'preview_expired');
  const saved=await s.run(args);
  assert.equal(saved.data?.verified,true,JSON.stringify(saved));
  assert.equal(saved.data.public,0);
  assert.equal(s.closed,1);
  assert.deepEqual(s.operations,create?['POST','upload','PUT']:['upload','PUT']);
  assert.ok(s.doc.content.startsWith(create?'<!doctype lake>':original));
  assert.match(s.doc.body,/&lt;td&gt;/);
  assert.match(s.doc.body,/photo &quot; &amp; &lt;b&gt;/);
  assert.match(s.doc.body,/one=1&amp;two=2/);
  assert.match(s.doc.body,/<h2 .*Heading &lt;&amp;&gt;/);
  assert.match(s.doc.content,/<strong><em>|<em><strong>/);
  const cards=[...s.doc.content.matchAll(/value="data:([^"]+)"/g)].map(m=>JSON.parse(decodeURIComponent(m[1])));
  assert.equal(cards[0].src,imageURL);
  assert.equal(cards[1].code,blocks[4].code);
  assert.equal((await s.run(args)).error,'preview_expired');
  assert.equal(s.opened,1);
});

test('rich replacement only consumes an isolated paragraph',async()=>{
  const s=setup();
  for(const old_text of ['original','replace']) assert.equal((await s.run({...target,blocks,old_text})).error,'paragraph_required');
  const args=await s.plan({old_text:'replace me'});
  assert.equal((await s.run(args)).data?.verified,true);
  assert.ok(!s.doc.content.includes('replace me'));
  assert.ok(s.doc.content.startsWith('<p><strong>original</strong></p><h2'));
  const revision=compose(s.doc,{old_text:'Heading <&>',text:'New heading'});
  assert.ok(revision.body_asl===s.doc.content.replace('Heading &lt;&amp;&gt;','New heading'));
});

test('stale versions, failed uploads, changed accounts and adopted tabs do not save',async()=>{
  for(const mode of ['concurrent','draft','fail','badUrl','rejected','switched','adopt']) {
    const s=setup();
    const args=await s.plan();
    s[mode]=true;
    const res=await s.run(args);
    assert.ok(res.error,mode);
    if(mode==='badUrl') assert.equal(res.error,'upload_address');
    if(mode==='rejected') assert.equal(res.error,'upload_rejected');
    assert.equal(s.operations.includes('PUT'),false);
    assert.equal(s.closed,mode==='adopt'?0:1);
    if(mode==='switched'||mode==='adopt') assert.equal(s.operations.length,0);
    assert.equal((await s.run(args)).error!==undefined,true);
    assert.equal(s.opened,1);
  }
  const t=setup(true);
  t.fail=true;
  const partial=await t.run(await t.plan());
  assert.equal(partial.data.created,true);
  assert.equal(partial.data.verified,false);
  assert.equal(partial.data.doc_id,9);
  assert.deepEqual(t.operations,['POST','upload']);
});

test('invalid blocks and raw URLs fail before creation or tab use',async()=>{
  const s=setup(true);
  for(const input of [{}, {blocks,text:'both'},{blocks:[]}, ...[
    {...blocks[0],level:9},{type:'html',text:'<img>'},{type:'image',url:imageURL},
    {type:'image',data:'not data'},{type:'table',rows:[['x'],['x','y']]},
    {...blocks[4],language:'js" onclick="bad'}, {...blocks[0],text:'a\nb'}
  ].map(b=>({blocks:[b]}))]){
    assert.ok((await s.run({book_id:7,title:'New',...input})).error);
  }
  assert.equal(s.opened,0);
  assert.equal(s.operations.length,0);
  await assert.rejects(inspectBlocks(Array(7).fill(blocks[2])),/too_large/);
});

test('create in a selected folder, reuse a hosted image and encode inline links without tabs',async()=>{
  const s=setup(true);
  const input=[{type:'image',src:imageURL},{type:'paragraph',runs:[
    {text:'a < b',code:true},{text:'example',href:'https://example.org/',bold:true}
  ]}];
  const args=await s.plan({parent_uuid:'folder',blocks:input});
  assert.equal((await s.run({...args,parent_uuid:'wrong'})).error,'invalid_parent');
  assert.equal((await s.run(args)).data.verified,true);
  assert.equal(s.doc.target_uuid,'folder');
  assert.equal(s.doc.action,'appendChild');
  assert.equal(s.opened,0);
  assert.match(s.doc.body_asl,/<code>.*a &lt; b/);
  assert.match(s.doc.body,/<a href="https:\/\/example.org\/"><strong>/);
  assert.match(s.doc.body,/example.png\?one=1&amp;two=2/);
});

test('reject external images and insecure link payloads before writing',async()=>{
  const s=setup();
  for(const block of [{type:'image',src:'https://cdn.nlark.com.example.org/a.png'},
    {type:'paragraph',runs:[{text:'bad',href:'javascript:alert(1)'}]}]) {
    assert.ok((await s.run({...target,blocks:[block]})).error);
  }
  assert.equal(s.opened,0);
  assert.equal(s.operations.length,0);
});

test('code names are previewed, bound to the request and escaped in both formats',async()=>{
  const s=setup();
  const name='类 "A" <B> & </code>';
  const item={...blocks[4],name};
  for(const invalid of ['',' ','a\nb','x'.repeat(257),false,'a\u0001']) {
    assert.equal((await s.run({...target,blocks:[{...item,name:invalid}]})).error,'bad_request');
  }
  const plan=await s.run({...target,blocks:[item]});
  assert.equal(plan.data.blocks[0].name,name);
  const submit={...target,dry_run:false,preview_id:plan.data.preview_id};
  assert.equal((await s.run({...submit,blocks:[{...item,name:'other'}]})).error,'preview_expired');
  assert.equal((await s.run({...submit,blocks:[item]})).data.verified,true);
  assert.ok(s.doc.body.includes('data-name="类 &quot;A&quot; &lt;B&gt; &amp; &lt;/code&gt;"'));
  const value=JSON.parse(decodeURIComponent(s.doc.content.match(/value="data:([^"]+)"/)[1]));
  assert.equal(value.name,name);
  assert.equal(value.code,item.code);
});

test('naming existing code preserves anchors, settings, code and adjacent sections',async()=>{
  const title='<h3 id="demo">Demo</h3>',group='<h4 id="group"><span id="label">group</span></h4>';
  const next='<h2 id="next">Next</h2><p>unchanged</p>';
  const value={id:'abc',mode:'java',code:blocks[4].code,theme:'Light',collapsed:true,name:''};
  const card=v=>'<card type="inline" name="codeblock" value="data:'+encodeURIComponent(JSON.stringify(v))+'"></card>';
  const before=title+group+'<h5 id="class">Test</h5>'+card(value)+next;
  const doc={body_asl:before,body:'<div class="lake-content">'+before+'</div>'};
  const args={section_id:'demo',section_action:'replace',include_subsections:true,
    blocks:[{type:'heading',level:4,text:'group'},{...blocks[4],name:'Test'}]};
  const after=compose(doc,args);
  assert.equal(after.body_asl,title+group+card({...value,name:'Test'})+next);
  assert.ok(after.body_html.includes(group) && after.body_html.includes('data-name="Test"'));
  assert.ok(!after.body_html.includes('<h5'));
  assert.ok(after.body_html.includes('<pre id="abc"'));
  args.blocks[1].code='new code';
  const changed=compose(doc,args);
  assert.ok(changed.body_asl.includes('new%20code') && !changed.body_asl.includes('collapsed'));
});
