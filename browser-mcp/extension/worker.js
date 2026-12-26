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
  channel.onMessage.addListener(async ({id, request}) => {
    if (typeof id !== 'string') return;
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
