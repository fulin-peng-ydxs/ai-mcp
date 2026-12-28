(async function run(tools, options = {}) {
  // 仅处理结构化工具结果。消息和回复始终是数据，不作为代码执行。
  const owner = options.owner || 'run-' + Date.now() + '-' + Math.random().toString(36).slice(2)
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
  async function invoke(name, args) {
    const r = await tools[name](args)
    const raw = r.content?.[0]?.text || ''
    if (r.isError) throw new Error(raw)
    return JSON.parse(raw)
  }
  const app = (name, args) => invoke('mcp__codex_app__' + name, args)
  const bridge = (name, args = {}) => invoke('mcp__agent_ws__' + name, {owner, ...args})
  let recoverable = false
  let source

  async function save(id, reply) {
    const {threadId, turnId, messageId, originalChars} = reply
    if (!turnId) return bridge('finish', {id, ...reply})
    // wait_threads 的预览即使没有截断，也可能去掉标题和换行。
    // 只传定位信息，由 MCP 读取原文并直接写入回传队列。
    const result = await bridge('finish', {id, threadId, turnId, ...(messageId && {messageId})})
    if (result.state === 'saved') return
    if (result.state !== 'unavailable') throw new Error('unexpected finish state')
    let fallback = {error:'final_unavailable_or_truncated'}
    try {
      const h = await app('read_thread', {threadId, turnLimit:1, itemLimit:20})
      const current = h.turns?.[0]
      if (current?.id !== turnId) fallback = {error:'turn_changed'}
      else {
        const final = current.items.find(x => x.type === 'agentMessage' && x.phase === 'final_answer'
          && (!messageId || x.id === messageId))
        // originalChars 统计的是预览格式下的字符数，带 Markdown 的原文可能更长。
        if (typeof final?.text === 'string' && !final.textTruncated && !final.truncated
            && final.text.length >= (originalChars ?? 0) && final.text.length >= (final.originalChars ?? 0))
          fallback = {output:final.text}
      }
    } catch {
      // 无法确认完整性时返回明确错误，不发送预览。
    }
    return bridge('finish', {id, threadId, ...fallback})
  }

  async function localProjects() {
    const {projects} = await app('list_projects', {})
    return projects.filter(p => p?.hostId === 'local' && p.projectKind === 'local'
      && typeof p.path === 'string' && p.path.startsWith('/') && p.projectId)
  }

  // 清单与执行共用本机项目判断。仅传主路径，保留重复项由 MCP 排除歧义。
  let reportTimer
  async function refreshInventory(seconds) {
    let timeout
    let paths
    try {
      const deadline = new Promise((_, reject) => {
        timeout = setTimeout(() => reject(new Error('project timeout')), 15000)
      })
      paths = (await Promise.race([localProjects(), deadline])).map(p => p.path)
    } catch {
      // 省略 paths 代表读取失败，区别于成功读取到空清单。
    } finally {
      clearTimeout(timeout)
    }
    if (ending) return
    try {
      await bridge('refresh_inventory', paths ? {paths} : {})
    } catch {
      // MCP 会在过期后撤下旧能力。同步失败不终止聊天监听和结果回传。
    }
    if (!ending) reportTimer = setTimeout(() => refreshInventory(seconds), seconds * 1000)
  }

  async function resolve(job) {
    let threadId = job.threadId
    try {
      if (threadId) {
        let history
        try {
          history = await app('read_thread', {threadId, turnLimit:1, itemLimit:1, maxOutputCharsPerItem:0})
        } catch (e) {
          if (!/No Codex thread found|thread not found|no rollout found/i.test(e.message)) throw e
          threadId = undefined
        }
        if (history) {
          const thread = history.thread
          if (thread.hostId !== 'local' || thread.kind !== 'codex') return {error:'unsupported_thread'}
          const workspace = thread.cwd || ''
          if (job.workspace && job.workspace !== workspace) return {threadId, error:'workspace_mismatch'}
          // 同一调度器的前一轮可能尚未结束。申请工作空间后才决定是否报告忙碌。
          return {threadId, workspace, previous:history.turns?.[0]?.id,
            busy:thread.status.type === 'active' || history.turns?.[0]?.status === 'inProgress'}
        }
      }
      if (!job.workspace) return {workspace:'', target:{type:'projectless'}}
      const matches = (await localProjects()).filter(p => p.path === job.workspace)
      if (matches.length !== 1) return {error:'workspace_unavailable'}
      return {workspace:matches[0].path,
        target:{type:'project',projectId:matches[0].projectId,environment:{type:'local'}}}
    } catch {
      return {threadId, error:'lookup_failed_check_before_retry'}
    }
  }

  // 未绑定的任务共用历史扫描。分批处理，查完普通与归档历史后才能判定唯一或缺失。
  let scan
  async function findTitles(rows) {
    const wanted = new Set(rows.filter(r => !r.threadId).map(r => r.title))
    if (!wanted.size) return
    if (!scan) scan = {wanted, matches:new Map(), archived:false}
    for (let page=0; page<40; page++) {
      const {cursor,archived,matches} = scan
      const listing = await app('list_threads',{mode:'history',hostId:'local',source:'codex',
        archived,limit:50,...(cursor ? {cursor} : {})})
      if (!Array.isArray(listing.threads)) throw new Error('history unavailable')
      for (const t of listing.threads) {
        if (!scan.wanted.has(t.title) || t.hostId !== 'local' || t.kind !== 'codex' || !t.id) continue
        if (!matches.has(t.title)) matches.set(t.title,new Set())
        matches.get(t.title).add(t.id)
      }
      scan.cursor = listing.nextCursor
      if (!scan.cursor) {
        if (!archived) {
          scan.archived = true
          continue
        }
        const complete = scan
        scan = undefined
        return complete
      }
      if (scan.cursor === cursor) throw new Error('history cursor stalled')
    }
  }

  const retryTitles = new Map()
  async function recover(rows) {
    const unresolved = new Set((rows || []).filter(r => !r.threadId).map(r => r.title))
    for (const title of retryTitles.keys()) if (!unresolved.has(title)) retryTitles.delete(title)
    if (!unresolved.size) scan = undefined
    if (!rows?.length) return
    rows = rows.filter(row => row.threadId || !(retryTitles.get(row.title)?.until > Date.now()))
    let historyScan
    try { historyScan = await findTitles(rows) } catch { scan = undefined }
    for (const row of rows) {
      const {id,title,workspace} = row
      let threadId = row.threadId
      let reply
      if (!threadId) {
        if (scan || (historyScan && !historyScan.wanted.has(title))) continue
        const ms = Math.min(60000, (retryTitles.get(title)?.ms || 2500) * 2)
        retryTitles.set(title,{until:Date.now()+ms,ms})
        if (!historyScan) continue
        const ids = historyScan.matches.get(title)
        if (!ids) {
          reply = await bridge('recover_task',{id,missing:true})
          if (reply.state === 'saved') count++
          continue
        }
        if (ids.size !== 1) continue
        threadId = [...ids][0]
      }
      let history
      try {
        history = await app('read_thread',{threadId,turnLimit:1,itemLimit:1,maxOutputCharsPerItem:0})
      } catch {
        continue
      }
      const thread = history?.thread
      if (thread?.kind !== 'codex' || thread.hostId !== 'local' || thread.id !== threadId ||
          (workspace && thread.cwd !== workspace)) continue
      if (!row.threadId && (thread.title !== title || !Number.isFinite(thread.createdAt) ||
          thread.createdAt < row.started - 5)) continue
      const turn = history.turns?.[0]
      reply = await bridge('recover_task',{id,threadId,...(!row.threadId ? {title} : {}),
        ...(turn?.id && turn.status ? {latestTurn:turn.id,turnStatus:turn.status} : {})})
      if (reply.state === 'saved') count++
    }
  }

  async function recheck(holds) {
    for (const {id, threadId} of holds) {
      let history
      try {
        history = await app('read_thread', {threadId, turnLimit:1, itemLimit:1, maxOutputCharsPerItem:0})
      } catch {
        // 读取失败不等于会话结束，保留占用并在下一轮复查。
        continue
      }
      const thread = history?.thread
      const turn = history?.turns?.[0]
      if (thread?.kind !== 'codex' || thread.hostId !== 'local' ||
          thread.id !== threadId || !['idle','notLoaded'].includes(thread.status?.type) ||
          !['completed','failed','interrupted','cancelled'].includes(turn?.status)) continue
      await bridge('confirm_idle', {id, threadId})
    }
  }

  async function dispatch(job, route) {
    const {id, prompt, model, thinking} = job
    const params = {prompt}
    if (model) params.model = model
    if (thinking) params.thinking = thinking
    const previous = route.previous
    let threadId = route.threadId
    if (route.error) return {threadId, error:route.error}
    if (route.busy) return {threadId, error:'thread_busy'}
    let turnId
    let stage = 'dispatch'
    // 先持久化派发标识和续聊基线，再调用桌面。拿不到确认时绝不发送。
    if (recoverable) {
      const intent = await bridge('begin_dispatch',{id,...(threadId ? {threadId} : {}),
        ...(previous ? {previous} : {}),...(source ? {source} : {})})
      if (intent.state === 'deferred') return {requeued:true}
      if (intent.state !== 'sending' || !intent.title) throw new Error('dispatch not prepared')
      if (!threadId) params.title = intent.title
    }
    try {
      if (threadId) {
        const sent = await app('send_message_to_thread', {threadId, ...params})
        turnId = sent.turnId
      } else {
        const created = await app('create_thread', {target:route.target, ...params})
        threadId = created.threadId
        turnId = created.turnId
      }
      if (!threadId) throw new Error('no thread')
      stage = 'watch'
      await bridge('mark_thread', {id, threadId, ...(recoverable && turnId ? {turnId} : {})})
      const until = Date.now() + 86400000
      let afterCursor
      while (Date.now() < until) {
        const target = {threadId,hostId:'local'}
        if (afterCursor) target.afterCursor = afterCursor
        const result = await app('wait_threads',{targets:[target], timeoutMs:60000})
        const poll = result.polls?.[0]
        afterCursor = poll?.cursor
        const turn = poll?.latestTurn
        if (!turn || turn.id === previous) {
          await delay(500)
          continue
        }
        if (turnId && turn.id !== turnId) return recoverable ? {defer:true} : {threadId,error:'turn_changed'}
        turnId = turn.id
        if (turn.status === 'completed') {
          const last = poll.latestAssistantMessage
          const same = last?.turnId === turnId && last.phase === 'final_answer'
          return {threadId, turnId, ...(same && {messageId:last.id, originalChars:last.originalChars})}
        }
        if (turn.status !== 'inProgress') return {threadId,error:'turn_' + turn.status}
        if (/attention|approval|input/i.test(result.wake?.reason || '')) return {threadId,error:'needs_attention'}
        if (!result.timedOut) await delay(500)
      }
      return {threadId,error:'worker_timeout_check_thread'}
    } catch (e) {
      const denied = /rejected due to unacceptable risk|approval (denied|rejected)|被拒绝|审批拒绝/i.test(e.message)
      if (recoverable && !denied) return {defer:true}
      return {...(threadId ? {threadId} : {}),error:denied ? 'approval_denied' : stage + '_failed_check_before_retry'}
    }
  }

  let count = 0
  let owns = false
  let nextState = 'stopped'
  let failure
  let waiting = false
  let timer
  let ending = false
  // 空闲时重新进入阻塞调用即心跳。工作空间满载或等待桌面工具时独立续期。
  function scheduleHeartbeat(ms) {
    timer = setTimeout(async () => {
      try {
        if (!waiting && !ending && !failure) {
          const reply = await bridge('heartbeat')
          if (reply.state !== 'ready') throw new Error('listener expired')
        }
      } catch (error) {
        if (!ending) failure = error
      }
      if (!ending && !failure) scheduleHeartbeat(ms)
    }, ms)
  }
  const running = new Set()
  function launch(job, route) {
    const work = dispatch(job, route)
      .then(async reply => {
        if (reply.requeued) return
        if (reply.defer) {
          await bridge('recover_task',{id:job.id,defer:true})
          return
        }
        await save(job.id,reply)
        count++
      })
      .catch(error => { failure = error })
      .finally(() => running.delete(work))
    running.add(work)
  }

  try {
    const start = await bridge('heartbeat', {start:true})
    if (start.state === 'takeover_failed') {
      throw new Error(start.reason === 'locked' ? '旧 MCP 仍持锁，接管失败' : '无法安全核验或终止旧 MCP，请检查监听进程')
    }
    if (start.state === 'duplicate' && start.heartbeatAt && start.heartbeatTimeout &&
        Date.now()/1000 - start.heartbeatAt > start.heartbeatTimeout + 10) {
      throw new Error('调度心跳已过期但监听锁仍被占用，请检查 agent-ws 进程')
    }
    if (start.state === 'duplicate' || start.state === 'stopped') return {state:start.state, count}
    if (start.state !== 'ready' || !(start.seconds > 0)) throw new Error('heartbeat unavailable')
    owns = true
    scheduleHeartbeat(start.seconds * 1000)
    if (start.reportSeconds) await refreshInventory(start.reportSeconds)
    recoverable = start.recoverable === true
    if (recoverable && typeof tools.exec_command === 'function') {
      try {
        const env = await tools.exec_command({cmd:'printenv CODEX_THREAD_ID',max_output_tokens:100})
        if (env.exit_code === 0 && /^[a-f0-9-]{36}$/.test(env.output.trim())) source = env.output.trim()
      } catch { /* 缺少来源时仍须核对原始任务内容及轮次 */ }
    }
    for (;;) {
      if (failure) throw failure
      if (options.limit && count + running.size >= options.limit) {
        await Promise.all(running)
        if (failure) throw failure
        return {state:'limit', count}
      }
      waiting = true
      const next = await bridge('wait_for_message', {parallel:true})
      waiting = false
      if (next.state === 'expired' || next.state === 'duplicate') {
        owns = false
        throw new Error('listener ownership lost')
      }
      owns = next.state !== 'exit' && next.state !== 'stopped'
      if (failure) throw failure
      if (next.state === 'renew' || next.state === 'heartbeat') continue
      if (next.state === 'recheck') {
        await recover(next.recoveries)
        await recheck(next.holds)
        continue
      }
      if (next.state === 'busy') {
        if (running.size) await Promise.race(running)
        continue
      }
      if (!owns) {
        nextState = next.state
        break
      }
      if (next.state === 'stopping') break
      if (next.state !== 'candidate') throw new Error('unexpected scheduler state')
      const job = next.job
      let route = await resolve(job)
      if (failure) throw failure
      const claim = await bridge('claim_task', {id:job.id, workspace:route.workspace || '',
        ...(recoverable ? {recoverable:true} : {})})
      if (claim.state === 'stopping') break
      if (claim.state === 'deferred') continue
      if (claim.state !== 'claimed') throw new Error('unexpected claim state')
      if (route.busy) {
        // 上一轮可能在查询状态和获得执行权之间完成。再核实一次，不跨目录改派。
        const fresh = await resolve(job)
        if (fresh.threadId === route.threadId && fresh.workspace === route.workspace) route = fresh
        if ((await bridge('heartbeat')).state !== 'ready') throw new Error('listener expired')
      }
      launch(job, route)
    }
    await Promise.all(running)
    if (failure) throw failure
    return {state:nextState, count}
  } finally {
    await Promise.all(running)
    ending = true
    clearTimeout(timer)
    clearTimeout(reportTimer)
    if (owns) await bridge('release').catch(()=>{})
  }
})
