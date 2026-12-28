// test_parallel.py 启动此脚本。仅模拟桌面会话，调度器、MCP 和 WebSocket 使用实际实现。
const fs = require('node:fs')
const {randomUUID} = require('node:crypto')
const {resolve} = require('node:path')
const {spawn} = require('node:child_process')
const {createInterface} = require('node:readline')
const run = eval(fs.readFileSync('dispatch.js', 'utf8'))
const dir = process.env.CODEX_HOME
if (!dir || !fs.existsSync(dir + '/test-workspace')) throw Error('temporary workspace required')
const opts = {cwd:dir, stdio:['pipe','pipe','inherit']}
const mcp = process.env.TEST_TAKEOVER === '1'
  ? spawn(resolve(dir,'.codex-mcp/websocket/run.sh'), [], opts)
  : spawn(resolve('.venv/bin/python'), ['-B', '-u', resolve('.codex-mcp/websocket/server.py')], opts)
const calls = new Map()
let serial = 0
createInterface({input:mcp.stdout}).on('line', line => {
  const {id,result} = JSON.parse(line)
  calls.get(id)(result)
  calls.delete(id)
})
function call(name, args) {
  return new Promise(done => {
    const id = ++serial
    calls.set(id,done)
    mcp.stdin.write(JSON.stringify({jsonrpc:'2.0',id,method:'tools/call',params:{name,arguments:args}})+'\n')
  })
}
const response = data => ({content:[{text:JSON.stringify(data)}]})
const projects = ['A','B','C'].map(projectId => ({projectId, path:dir+'/'+projectId,
  hostId:'local',projectKind:'local'}))
const threads = new Map([['00000000-0000-4000-8000-000000000001',{cwd:dir+'/A'}]])
const events = []
const sessions = dir+'/sessions/2026/01/01/'
fs.mkdirSync(sessions,{recursive:true})
function start(threadId,cwd,prompt) {
  const turnId = randomUUID()
  threads.set(threadId,{cwd,prompt,turnId,active:true})
  events.push(['start',prompt,cwd])
  return response({threadId,turnId})
}
const tools = {
  mcp__codex_app__list_threads({archived,cursor}) {
    if (!process.env.TEST_FIND_TITLE) throw Error('unexpected history scan')
    if (archived) return response({threads:[]})
    if (!cursor) return response({threads:[],nextCursor:'page2'})
    return response({threads:[{id:'00000000-0000-4000-8000-000000000001',kind:'codex',hostId:'local',
      title:process.env.TEST_FIND_TITLE}]})
  },
  mcp__codex_app__list_projects: () => response({projects}),
  mcp__codex_app__create_thread({target,prompt}) {
    const project = projects.find(p => p.projectId === target.projectId)
    if (target.type !== 'project' || target.environment.type !== 'local' || !project) throw Error('target')
    return start(randomUUID(),project.path,prompt)
  },
  mcp__codex_app__read_thread({threadId}) {
    const t = threads.get(threadId)
    if (!t) throw Error('thread not found')
    if (process.env.TEST_FIND_TITLE && threadId === '00000000-0000-4000-8000-000000000001') {
      const active = !fs.existsSync(dir+'/finished')
      events.push([active?'monitoring':'completed'])
      return response({thread:{id:threadId,hostId:'local',kind:'codex',cwd:t.cwd,
        title:process.env.TEST_FIND_TITLE,createdAt:Math.floor(Date.now()/1000),status:{type:active?'active':'idle'}},
        turns:[{id:'target',status:active?'inProgress':'completed'}]})
    }
    if (process.env.TEST_INTERRUPTED && threadId === '00000000-0000-4000-8000-000000000001') {
      if (!t.checked) {
        t.checked = true
        events.push(['lookup-failed'])
        throw Error('temporary read error')
      }
      t.active = !fs.existsSync(dir+'/finished')
      events.push([t.active ? 'old-active' : 'old-done'])
      if (t.active) fs.writeFileSync(dir+'/checked', 'active')
      return response({thread:{id:threadId,hostId:'local',kind:'codex',cwd:t.cwd,
        status:{type:t.active?'active':'notLoaded'}},
        turns:[{id:'old',status:t.active?'inProgress':'completed'}]})
    }
    return response({thread:{id:threadId,hostId:'local',kind:'codex',cwd:t.cwd,status:{type:t.active?'active':'idle'}},
      turns:t.turnId ? [{id:t.turnId,status:t.active?'inProgress':'completed'}] : []})
  },
  mcp__codex_app__send_message_to_thread({threadId,prompt}) {
    return start(threadId,threads.get(threadId).cwd,prompt)
  },
  async mcp__codex_app__wait_threads({targets}) {
    const {threadId} = targets[0]
    const t = threads.get(threadId)
    const {turnId,prompt,cwd} = t
    // 串行满载时故意执行超过心跳超时窗口，验证调度脚本独立续期。
    const slow = process.env.WS_MAX_CONCURRENCY === '1' ? 3600 : 600
    await new Promise(done => setTimeout(done,prompt === 'A1' ? slow : 60))
    const message = randomUUID()
    const text = 'reply-'+prompt
    const file = sessions+'rollout-test-'+threadId+'.jsonl'
    const record = (type,payload) => fs.appendFileSync(file,JSON.stringify({type,payload})+'\n')
    if (!fs.existsSync(file)) record('session_meta',{id:threadId})
    record('event_msg',{type:'task_started',turn_id:turnId})
    record('response_item',{type:'message',id:message,role:'assistant',phase:'final_answer',
      content:[{type:'output_text',text}]})
    record('event_msg',{type:'task_complete',turn_id:turnId,last_agent_message:text})
    events.push(['end',prompt,cwd])
    t.active = false
    return response({polls:[{latestTurn:{id:turnId,status:'completed'},
      latestAssistantMessage:{id:message,turnId,phase:'final_answer',text}}]})
  }
}
for (const name of ['heartbeat','refresh_inventory','wait_for_message','claim_task','begin_dispatch','recover_task','mark_thread','confirm_idle','finish','release']) {
  tools['mcp__agent_ws__'+name] = args => call(name,args)
}
run(tools).then(result => console.log(JSON.stringify({result,events}))).finally(()=>mcp.stdin.end())
