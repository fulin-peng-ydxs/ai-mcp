const assert = require('node:assert/strict')
const run = eval(require('node:fs').readFileSync('dispatch.js','utf8'))
const longReplies = {
  '6': {original:20000, returned:20000},
  '7': {original:20001, returned:20001},
  '8': {original:40081, local:true},
  '9': {original:20000, returned:20001}, // 预览去掉了 Markdown
  '10': {original:20001, returned:20000} // 备用接口返回不完整
}
const jobs = [
  {id:'1', prompt:'原文1',model:'demo',thinking:'high'},
  {id:'2', prompt:'原文2',threadId:'one'},
  {id:'3', prompt:'原文3',threadId:'missing'},
  {id:'4', prompt:'原文4',threadId:'busy'},
  {id:'5', prompt:'原文5',threadId:'denied'},
  ...Object.keys(longReplies).map(id=>({id, prompt:'长回复'+id}))
]
const saved = []
const response = data => ({content:[{text:JSON.stringify(data)}]})
let current, worker, active = false
const tools = {
  mcp__agent_ws__heartbeat: () => response({state:'ready',seconds:60}),
  mcp__agent_ws__wait_for_message({parallel}) {
    assert(parallel)
    if (active || current && !saved.some(r => r.id === current.id)) return response({state:'busy'})
    current = jobs.shift()
    return response(current ? {state:'candidate',job:current} : {state:'exit'})
  },
  mcp__agent_ws__claim_task: () => response({state:'claimed'}),
  mcp__agent_ws__mark_thread({threadId}) {
    worker = threadId
    return response({})
  },
  mcp__agent_ws__finish(r) {
    if (r.turnId) {
      if (longReplies[r.id]) assert.equal(r.messageId, 'msg')
      assert.equal(r.turnId, 'turn')
      assert(!('output' in r))
      if (!longReplies[r.id]?.local) return response({state:'unavailable'})
    }
    saved.push(r)
    active = false
    return response({state:'saved'})
  },
  mcp__agent_ws__release: () => response({}),
  mcp__codex_app__read_thread({threadId}) {
    if (active) {
      const fixture = longReplies[current.id]
      const text = fixture ? '字'.repeat(fixture.returned) : 'reply'+current.id
      return response({turns:[{id:'turn',items:[{id:'msg',type:'agentMessage',phase:'final_answer',text}]}]})
    }
    if (threadId === 'missing') throw Error('No Codex thread found')
    if (threadId === 'denied') throw Error('permission denied')
    return response({thread:{kind:'codex',hostId:'local',status:{type:threadId === 'busy'?'active':'idle'}}})
  },
  mcp__codex_app__create_thread(p) {
    assert.equal(p.prompt,current.prompt)
    assert.equal(p.model,current.model)
    assert.equal(p.thinking,current.thinking)
    active = true
    return response({threadId:'new'+current.id})
  },
  mcp__codex_app__send_message_to_thread(p) {
    assert.equal(p.threadId,'one')
    assert.equal(p.prompt,current.prompt)
    active = true
    return response({turnId:'turn'})
  },
  mcp__codex_app__wait_threads({targets}) {
    assert.equal(worker,targets[0].threadId)
    const fixture = longReplies[current.id]
    if (fixture) return response({polls:[{latestTurn:{id:'turn',status:'completed'},
      latestAssistantMessage:{turnId:'turn',id:'msg',phase:'final_answer',
        text:'字'.repeat(2000),truncated:true,originalChars:fixture.original}}]})
    return response({polls:[{latestTurn:{id:'turn',status:'completed'},
      latestAssistantMessage:{turnId:'turn',phase:'final_answer',text:'reply'+current.id}}]})
  }
}
run(tools).then(r=>{
  assert.equal(r.count,10)
  assert.equal(saved.length,10)
  assert.deepEqual(saved.slice(0,5).map(x=>x.threadId),['new1','one','new3','busy','denied'])
  assert.deepEqual(saved.slice(0,5).map(x=>x.output||x.error),['reply1','reply2','reply3','thread_busy','lookup_failed_check_before_retry'])
  assert.equal(saved[5].output.length,20000)
  assert.equal(saved[6].output.length,20001)
  assert.equal(saved[7].turnId,'turn')
  assert.equal(saved[8].output.length,20001)
  assert.equal(saved[9].error,'final_unavailable_or_truncated')
  console.log('PASS')
})

// 同名、缺页、临时错误不得误认，续聊只核查原线程。原聊天与测试任务均不重发。
async function testLookup() {
  let turn = 0
  const requests = []
  const discoveries = ['duplicate','incomplete','wrong-workspace','unique','missing']
  const other = {
    mcp__agent_ws__heartbeat:()=>response({state:'ready',seconds:10,recoverable:true}),
    mcp__agent_ws__wait_for_message(){
      const title=discoveries[turn++]
      if (!title) return response({state:'exit'})
      return response({state:'recheck',holds:[],recoveries:[
        {id:title,title,workspace:'/test',started:10},
        {id:'pinned',threadId:'known',workspace:'/test'}
      ]})
    },
    mcp__codex_app__list_threads({archived,cursor}) {
      const title=discoveries[turn-1]
      if (archived || title==='missing') return response({threads:[]})
      if (cursor && title==='incomplete') throw Error('list failed')
      if (cursor && title!=='duplicate') return response({threads:[]})
      const row={id:cursor?'second':'first',title,kind:'codex',hostId:'local'}
      return response({threads:[row],nextCursor:cursor?undefined:'page2'})
    },
    mcp__codex_app__read_thread({threadId}) {
      const title=discoveries[turn-1]
      const cwd=title==='wrong-workspace' && threadId!=='known'?'/other':'/test'
      return response({thread:{id:threadId,title,hostId:'local',kind:'codex',createdAt:10,cwd},turns:[]})
    },
    mcp__agent_ws__recover_task({id,missing,threadId}){
      requests.push([id,missing,threadId])
      return response({state:'pending'})
    }
  }
  await run(other)
  assert.deepEqual(requests.filter(r=>r[0]!=='pinned'),[['unique',undefined,'first'],['missing',true,undefined]])
  assert.equal(requests.filter(r=>r[0]==='pinned' && r[2]==='known').length,5)
  console.log('RECOVERY PASS')
}
testLookup()

// 只有取得监听权且 MCP 已开启上报时才查询项目，失败与空清单必须区分。
async function testInventory() {
  const local = {hostId:'local', projectKind:'local', projectId:'p', path:'/project', rootPaths:['/project','/extra']}
  const reports = []
  let reads = 0
  const fake = {
    mcp__agent_ws__heartbeat:()=>response({state:'ready',seconds:60}),
    mcp__agent_ws__wait_for_message:()=>response({state:'exit'}),
    mcp__codex_app__list_projects() {
      reads++
      if (reads===2) throw Error('projects unavailable')
      return response({projects:reads===1 ? [
        local, {...local,projectId:'second'}, {...local,hostId:'remote'},
        {...local,projectKind:'remote'}, {...local,path:'relative'}
      ] : []})
    },
    mcp__agent_ws__refresh_inventory(args) {
      reports.push(args)
      return response({state:'updated'})
    }
  }
  await run(fake)
  assert.equal(reads,0)
  fake.mcp__agent_ws__heartbeat=()=>response({state:'ready',seconds:60,reportSeconds:300})
  const owner='test'
  for (let i=0;i<3;i++) await run(fake,{owner})
  assert.deepEqual(reports,[{owner,paths:['/project','/project']},{owner},{owner,paths:[]}])
  console.log('INVENTORY PASS')
}
testInventory()

// 领取后、真正调用桌面之前断线，MCP 已经原位重排。不得新建聊天或提前结束任务。
async function testLostConnection() {
  let offered = false, intents = 0, chats = 0, finishes = 0
  const fake = {
    mcp__agent_ws__heartbeat:()=>response({state:'ready',seconds:60,recoverable:true}),
    mcp__agent_ws__wait_for_message() {
      if (offered) return response({state:'exit'})
      offered = true
      return response({state:'candidate',job:{id:'retry',prompt:'test'}})
    },
    mcp__agent_ws__claim_task:()=>response({state:'claimed'}),
    mcp__agent_ws__begin_dispatch() {
      intents++
      return response({state:'deferred'})
    },
    mcp__codex_app__create_thread() { chats++ },
    mcp__agent_ws__finish() { finishes++ }
  }
  assert.deepEqual(await run(fake),{state:'exit',count:0})
  assert.deepEqual([intents,chats,finishes],[1,0,0])
  console.log('DISCONNECT PASS')
}
testLostConnection()
