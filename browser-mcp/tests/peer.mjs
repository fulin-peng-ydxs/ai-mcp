// Run the packaged worker in an isolated fixture. No real network or Chrome APIs.
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {once} from 'node:events';
import {spawn} from 'node:child_process';
import assert from 'node:assert/strict';

import {webcrypto} from 'node:crypto';
globalThis.crypto ??= webcrypto;
const book = {id:7,user_id:42,public:0,name:'Demo',slug:'book',items_count:1};
const doc = {book_id:7,user_id:42,status:1,public:0,draft_version:1,body_asl:'<p>before</p>',body_draft_asl:'<p>before</p>',body:'<div class="lake-content"><p>before</p></div>',body_draft:'<div class="lake-content"><p>before</p></div>',id:9,slug:'note',title:'Fixture',format:'lake',
  content:'<p>before</p>',content_updated_at:'v1'};
const accounts = {'www.yuque.com':'reader', 'tickets.example.invalid':'tester'};
globalThis.fetch = async (url,options) => {
  if(url.pathname==='/api/docs/9/content') {
    assert.equal(options.method,'PUT');
    assert.equal(options.headers['x-csrf-token'],'fixture');
    const data=JSON.parse(options.body);
    assert.equal(data.draft_version,1);
    doc.body=doc.body_draft=data.body_html;
    doc.body_asl=doc.body_draft_asl=doc.content=data.body_asl;
    doc.content_updated_at='v2';
    doc.draft_version++;
    return Response.json({data:doc});
  }
  assert.equal(options.method,'GET');
  assert.equal(options.credentials,'include');
  assert.equal(options.redirect,'manual');
  const login = accounts[url.host];
  assert.ok(login);
  const path = url.pathname;
  if (url.host === 'www.yuque.com') {
    if (path === '/api/mine') return Response.json({data:{id:42,login,secret:'must-hide'}});
    if (path === '/api/mine/book_stacks') return Response.json({data:[{name:'group',books:[book]}]});
    if (path === '/api/docs') return Response.json({data:[doc,{...doc,id:10,slug:'other'}],meta:{total:-1}});
    if (path === '/api/docs/note') return Response.json({data:doc});
  } else {
    if (path === '/api/me') return Response.json({login});
    if (path === '/api/tickets/7') {
      return Response.json({id:7,title:'test',status:'open',assignee:login,secret:'must-hide'});
    }
    if (path === '/api/tickets/8') return Response.json({id:8,assignee:'other'});
  }
  throw Error('Unexpected route');
};

const host = spawn('./native.py',[],{stdio:['pipe','pipe','inherit']});
let onMessage;
const ignore = {addListener(){}};
globalThis.chrome = {
  cookies:{get:async()=>({value:'fixture'})},
  alarms:{onAlarm:ignore},
  action:{onClicked:ignore,setBadgeText(){}},
  runtime:{onStartup:ignore,onInstalled:ignore,connectNative(name) {
    assert.equal(name,'local.yuque.reader');
    return {
      onDisconnect:ignore,
      onMessage:{addListener(fn) {onMessage=fn;}},
      postMessage(message) {
        const raw=Buffer.from(JSON.stringify(message));
        const header=Buffer.alloc(4);
        header.writeUInt32LE(raw.length);
        host.stdin.write(Buffer.concat([header,raw]));
      }
    };
  }}
};
process.stdin.resume();
process.stdin.on('end',()=>host.stdin.end());
const manifest=JSON.parse(readFileSync('extension/manifest.json','utf8'));
await import(pathToFileURL(resolve('extension',manifest.background.service_worker)));
let buffer=Buffer.alloc(0);
host.stdout.on('data',chunk=>{
  buffer=Buffer.concat([buffer,chunk]);
  while (buffer.length>=4) {
    const end=4+buffer.readUInt32LE(0);
    if (buffer.length<end) return;
    onMessage(JSON.parse(buffer.subarray(4,end)));
    buffer=buffer.subarray(end);
  }
});
console.log(host.pid);
const [code]=await once(host,'close');
process.exit(code ?? 1);
