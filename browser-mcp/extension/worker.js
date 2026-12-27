import { read } from './registry.mjs';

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
  let pending;
  channel.onMessage.addListener(async ({id, request, chunk, offset, last}) => {
    if (typeof id !== 'string') return;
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
    const answer = await read(request);
    if (port === channel) channel.postMessage({id, ...answer});
  });
  chrome.action.setBadgeText({text: ''});
}
chrome.action.onClicked.addListener(connect);
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
