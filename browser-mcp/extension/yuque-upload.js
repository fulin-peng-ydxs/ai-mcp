// Only runs in the isolated world of a short-lived Yuque upload tab.
(() => {
  const page=location.href;
  if(window.top!==window || location.origin!=='https://www.yuque.com' ||
     !/^\?__browser_mcp_upload=[a-f\d-]{36}$/.test(location.search)) return;
  const hidden=()=>location.href===page && document.visibilityState==='hidden';
  const used=new Set();

  async function upload({docId,data,mime,csrf,timeout}) {
    const signal=AbortSignal.timeout(timeout);
    const options={mode:'same-origin',credentials:'same-origin',cache:'no-store',redirect:'error',signal};
    const form=new FormData();
    const bytes=Uint8Array.from(atob(data),c=>c.charCodeAt(0));
    const file=new File([bytes],mime==='image/png'?'image.png':'image.jpg',{type:mime});
    form.append('file',file,file.name);
    const query='attachable_type=Doc&attachable_id='+docId+'&ctoken='+encodeURIComponent(csrf)+'&type=image';
    const response=await fetch('/api/upload/attach?'+query,{
      ...options,method:'POST',body:form,
      headers:{Accept:'application/json','X-Requested-With':'XMLHttpRequest','x-csrf-token':csrf}
    });
    if(!response.ok) return {error:'upload_rejected'};
    return {url:(await response.json()).data?.url};
  }

  chrome.runtime.onMessage.addListener((request,sender,reply)=>{
    if(sender.id!==chrome.runtime.id || sender.tab || request.page!==page || !hidden()) return;
    if(request.op==='ready') {
      reply({ready:true});
      return;
    }
    if(request.op!=='upload' || !Number.isSafeInteger(request.docId) || request.docId<=0 ||
        !Number.isSafeInteger(request.index) || request.index<0 || request.index>=6 || used.has(request.index)) return;
    used.add(request.index);
    upload(request).then(reply,()=>reply({error:'upload_unconfirmed'}));
    return true;
  });
})();
