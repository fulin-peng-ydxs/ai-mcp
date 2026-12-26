// Run the packaged worker in an isolated fixture. No real network or Chrome APIs.
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {once} from 'node:events';
import {spawn} from 'node:child_process';
import assert from 'node:assert/strict';

const accounts = {'www.yuque.com':'reader', 'tickets.example.invalid':'tester'};
globalThis.fetch = async (url,options) => {
  assert.equal(options.method,'GET');
  assert.equal(options.credentials,'include');
  assert.equal(options.redirect,'manual');
  const login = accounts[url.host];
  assert.ok(login);
  const path = url.pathname;
  if (url.host === 'www.yuque.com') {
    if (path === '/api/mine') return Response.json({data:{login,secret:'must-hide'}});
    if (path === '/api/mine/book_stacks') return Response.json({data:[{name:'group',books:[]}]});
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
