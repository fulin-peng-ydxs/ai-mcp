import {check} from './framework.mjs';

const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));

export function imageURL(value) {
  check(typeof value==='string' && value.length<=4096 && /^(https:)?\/\//.test(value),'upload_address');
  const url=new URL(value,'https://www.yuque.com');
  check(url.protocol==='https:' && !url.username && !url.password && !url.port &&
    /(^|\.)(yuque\.com|yuque\.cn|yuque-cdn\.com|nlark\.com|alipayobjects\.com)$/.test(url.hostname),
    'upload_address');
  return url.href;
}

async function waitForPage(tabId,page,signal) {
  for(let attempt=0;attempt<32 && !signal.aborted;attempt++) {
    const ready=await chrome.tabs.sendMessage(tabId,{op:'ready',page},{frameId:0}).catch(()=>null);
    if(ready?.ready) return;
    await wait(200);
  }
  throw Error('upload_unavailable');
}

// Yuque needs a real same-origin referrer for attachments. Never reuse a user's tab.
export async function uploadImages(ctx,ref,summary) {
  const page=ref.url+'?__browser_mcp_upload='+crypto.randomUUID();
  const urls=[];
  let tabId,groupId,started=false;
  try {
    const win=await chrome.windows.getLastFocused({windowTypes:['normal']});
    check(win?.id>=0 && win.type==='normal' && !win.incognito && !ctx.signal.aborted);
    check(chrome.tabGroups?.update);
    const tab=await chrome.tabs.create({windowId:win.id,active:false,url:'about:blank'});
    tabId=tab.id;
    check(!tab.active && tab.windowId===win.id);
    groupId=await chrome.tabs.group({tabIds:[tabId],createProperties:{windowId:win.id}});
    check(groupId>=0);
    await chrome.tabGroups.update(groupId,{title:'语雀图片上传 · '+ref.title.slice(0,30)});
    const initial=await chrome.tabs.get(tabId);
    check(!initial.active && initial.groupId===groupId && !ctx.signal.aborted);
    await chrome.tabs.update(tabId,{url:page});
    await waitForPage(tabId,page,ctx.signal);
    let index=0;
    for(const [i,item] of summary.entries()) {
      if(item.type!=='image' || item.src) continue;
      check(await ctx.user()===ctx.owner,'account_changed');
      const token=await chrome.cookies.get({url:'https://www.yuque.com/',name:'yuque_ctoken'});
      check(token?.value && !token.httpOnly);
      const current=await chrome.tabs.get(tabId);
      check(current.groupId===groupId && current.url===page && !current.active && !current.pendingUrl);
      const timeout=Math.min(12000,ctx.deadline-Date.now()-2000);
      check(timeout>0 && !ctx.signal.aborted);
      started=true;
      const response=await chrome.tabs.sendMessage(tabId,{
        op:'upload',page,index:index++,docId:ref.doc_id,
        data:ctx.args.blocks[i].data,mime:item.mime,csrf:token.value,timeout
      },{frameId:0});
      if(response?.error==='upload_rejected') throw Error('upload_rejected');
      check(response && !response.error,'upload_unconfirmed');
      urls[i]=imageURL(response.url);
    }
    return urls;
  } catch (error) {
    if(['upload_address','upload_rejected','account_changed'].includes(error.message)) throw error;
    throw Error(started?'upload_unconfirmed':'upload_unavailable');
  } finally {
    if(tabId!==undefined) {
      const t=await chrome.tabs.get(tabId).catch(()=>null);
      // An activated, moved or repurposed tab belongs to the user now.
      if(t && !t.active && (groupId===undefined || t.groupId===groupId) &&
         (!t.pendingUrl || t.pendingUrl===page) && (t.url===page || t.url==='about:blank' || t.pendingUrl===page ||
           (!t.url && t.groupId===groupId && t.status==='loading')))
        await chrome.tabs.remove(tabId).catch(()=>{});
    }
  }
}
