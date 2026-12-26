import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createReader,define,tool,integer,text} from '../extension/framework.mjs';
import {read} from '../extension/registry.mjs';

const sample = {
  base:'https://example.invalid/api/',
  tools:{lookup:tool('test',{id:integer(1,5),q:text(20),flag:{type:'boolean'}},['id'])},
  identify:async()=> 'account',
  execute: async ({get})=>get('items')
};

test('unknown adapters and tools are rejected before a network request',async()=>{
  globalThis.fetch = async()=>assert.fail('unexpected network request');
  for (const adapter of [undefined,'','constructor','__proto__','unregistered']) {
    assert.equal((await read({adapter,tool:'health_check'})).error,'unknown_adapter');
  }
  const dispatch = createReader([define('test',sample)]);
  for (const args of [{},{id:1,origin:'https://example.invalid'},{id:true},{id:6},{id:1,q:' '},{id:1,flag:0}]) {
    assert.equal((await dispatch({adapter:'test',tool:'lookup',args})).error,'bad_request');
  }
  assert.equal((await dispatch({adapter:'test',tool:'constructor'})).error,'bad_request');
});

test('invalid or ambiguous registrations fail before any request',()=>{
  for(const base of ['http://example.invalid/','https://*.example.invalid/','https://u:p@example.invalid/',
    'https://example.invalid/api','https://example.invalid/a/?x=/','https://example.invalid/a/#/']) {
    assert.throws(()=>define('test',{...sample,base}));
  }
  assert.throws(()=>define('../test',sample));
  assert.throws(()=>define('test',{...sample,tools:{health_check:tool('other')}}));
  assert.throws(()=>createReader([define('test',sample),define('test',sample)]));
});

test('relative requests cannot escape the adapter prefix',async()=>{
  let calls=0;
  globalThis.fetch = async()=>{calls++; throw Error('unexpected network request');};
  for(const path of ['//example.invalid','https://other.invalid/', '../me','a/..','x?token=1','a#x',
    '%2e%2e/me','a\\b','/a','a%2fb']) {
    const dispatch=createReader([define('test',{...sample,execute:({get})=>get(path)})]);
    assert.equal((await dispatch({adapter:'test',tool:'lookup',args:{id:1}})).error,'bad_request');
  }
  assert.equal(calls,0);
});

test('a request for one adapter cannot reuse another adapter identity',async()=>{
  const first=define('first',sample);
  const second=define('second',{...sample,identify:async()=> 'other'});
  const dispatch=createReader([first,second]);
  assert.equal((await dispatch({adapter:'first',tool:'health_check',owner:'account'})).adapter,'first');
  assert.deepEqual(await dispatch({adapter:'second',tool:'health_check',owner:'account'}),{error:'account_changed'});
});
