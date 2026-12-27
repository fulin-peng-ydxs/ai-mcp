import { read } from './registry.mjs';

const instance=crypto.randomUUID();
let port;
function connect() {
  if (port) return;
  // Keep the installed native host ID so existing profiles can upgrade in place.
  const channel = chrome.runtime.connectNative('local.yuque.reader');
  port = channel;
  channel.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    port = undefined;
    chrome.action.setBadgeText({text: 'OFF'});
    chrome.alarms.create('reconnect', {delayInMinutes: 1});
  });
  // The native host serializes requests. Reassemble only its current authorized frame.
  let pending, restarting=false;
  async function handle({id, request, chunk, offset, last}) {
    if (typeof id !== 'string') return;
    if (restarting) {
      channel.postMessage({id,error:'bridge_offline'});
      return;
    }
    if (chunk !== undefined) {
      if (offset===0) pending={id,data:''};
      try {
        if (pending?.id!==id || pending.data.length!==offset || typeof chunk!=='string' ||
            offset+chunk.length>6*1024*1024) throw Error();
        pending.data+=chunk;
        if (!last) return;
        const bytes=Uint8Array.from(atob(pending.data),c=>c.charCodeAt(0));
        request=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
      } catch {
        pending=undefined;
        channel.postMessage({id,error:'bad_request'});
        return;
      }
    }
    pending=undefined;
    // Local maintenance frames are separate from adapter calls and never come from web pages.
    if (request && Object.keys(request).length===1 && ['status','reload'].includes(request.maintenance)) {
      channel.postMessage({id, version:chrome.runtime.getManifest().version, instance});
      if (request.maintenance === 'reload') {
        restarting=true;
        setTimeout(()=>chrome.runtime.reload(),100);
      }
      return;
    }
    const answer = await read(request);
    if (port === channel) channel.postMessage({id, ...answer});
  }
  channel.onMessage.addListener(handle);
  chrome.action.setBadgeText({text: ''});
}
chrome.action.onClicked.addListener(connect);
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
