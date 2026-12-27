// Trusted adapters define all paths. MCP arguments never select a host or HTTP method.
export function check(condition, code = 'invalid_response') {
  if (!condition) throw new Error(code);
}

export const integer = (minimum=1, maximum=Number.MAX_SAFE_INTEGER) =>
  ({type:'integer', minimum, maximum});
export const text = (maxLength=160, pattern) =>
  ({type:'string', minLength:1, maxLength, ...(pattern ? {pattern} : {})});
export const tool = (description, properties={}, required=[]) => ({
  description, inputSchema:{type:'object', properties, required, additionalProperties:false},
  annotations:{readOnlyHint:true, destructiveHint:false, idempotentHint:true, openWorldHint:true}
});

export function writeTool(description, properties, required, destructive=true) {
  const item = tool(description, {...properties, dry_run:{type:'boolean'},
    preview_id:text(36,'^[0-9a-f-]{36}$')}, required);
  item.annotations = {readOnlyHint:false, destructiveHint:destructive, idempotentHint:false, openWorldHint:true};
  return item;
}

const namePattern = /^[a-z][a-z0-9_]{0,47}$/;
export function define(name, adapter) {
  check(namePattern.test(name) && typeof adapter.identify === 'function' &&
    typeof adapter.execute === 'function', 'bad_adapter');
  const url = new URL(adapter.base);
  check(url.protocol === 'https:' && url.href === adapter.base && url.pathname.endsWith('/') &&
    !url.username && !url.password && !url.search && !url.hash && !url.port &&
    !url.hostname.includes('*'), 'bad_adapter');
  const tools = {health_check:tool('检查 Chrome 连接、登录状态及账号绑定。'), ...adapter.tools};
  check(!Object.hasOwn(adapter.tools, 'health_check'), 'bad_adapter');
  for (const [key, item] of Object.entries(tools)) {
    const {properties, required, additionalProperties} = item.inputSchema;
    check(namePattern.test(key) && item.description && (item.annotations?.readOnlyHint === true ||
      (item.annotations?.readOnlyHint === false && typeof item.annotations.destructiveHint === 'boolean' &&
       properties.dry_run?.type === 'boolean' && properties.preview_id?.type === 'string')) &&
      additionalProperties === false && required.every(k => Object.hasOwn(properties,k)), 'bad_adapter');
    for (const [arg,spec] of Object.entries(properties)) {
      check(namePattern.test(arg) && ['integer','string','boolean','array'].includes(spec.type), 'bad_adapter');
      if (spec.type==='array') check(spec.items && spec.minItems>0 && spec.maxItems<=256,'bad_adapter');
      if (spec.type === 'integer') {
        check(Number.isSafeInteger(spec.minimum) && Number.isSafeInteger(spec.maximum) &&
          spec.minimum <= spec.maximum, 'bad_adapter');
      }
      if (spec.type === 'string') {
        check(Number.isInteger(spec.maxLength) && spec.maxLength > 0 &&
          spec.maxLength <= 100000, 'bad_adapter');
        if (spec.pattern) new RegExp(spec.pattern);
      }
    }
  }
  return {...adapter, name, tools};
}

function matches(spec,value) {
  if(spec.oneOf) return spec.oneOf.filter(option=>matches(option,value)).length===1;
  if(spec.enum) return spec.enum.includes(value);
  switch(spec.type) {
    case 'array':
      return Array.isArray(value) && value.length>=spec.minItems && value.length<=spec.maxItems &&
        value.every(item=>matches(spec.items,item));
    case 'object':
      return value && typeof value==='object' && !Array.isArray(value) &&
        spec.required.every(key=>Object.hasOwn(value,key)) &&
        Object.entries(value).every(([k,v])=>Object.hasOwn(spec.properties,k) && matches(spec.properties[k],v));
    case 'integer':
      return Number.isSafeInteger(value) && value>=spec.minimum && value<=spec.maximum;
    case 'boolean':
      return typeof value==='boolean';
    case 'string':
      return typeof value==='string' && (!spec.minLength || value.trim().length>0) &&
        (value.length<=spec.maxLength || [...value].length<=spec.maxLength) &&
        (!spec.pattern || new RegExp(spec.pattern).test(value));
    default: return false;
  }
}

const errors = new Set(['login_required','forbidden','not_found','rate_limited',
  'invalid_response','account_changed','bad_request','out_of_scope','too_large',
  'timeout','unsupported_format','network_error','unknown_adapter','adapter_mismatch',
  'write_disabled','preview_expired','version_conflict','ambiguous_text','text_not_found',
  'csrf_unavailable','private_book_required','draft_conflict','duplicate_title',
  'create_unconfirmed','update_unconfirmed','no_change',
  'invalid_section','has_children','invalid_parent','invalid_recycle','operation_unconfirmed',
  'invalid_image','upload_unavailable','upload_unconfirmed','upload_address','upload_rejected','paragraph_required']);

async function requestJSON({base,csrfCookie}, path, params, signal, method='GET', payload) {
  // Only literal relative path segments. All variable query values go through URLSearchParams.
  check(typeof path === 'string' && path.split('/').every(s =>
    /^[A-Za-z0-9_.~-]+$/.test(s) && s !== '.' && s !== '..'), 'bad_request');
  const url = new URL(path,base);
  check(url.href.startsWith(base), 'out_of_scope');
  if (params) url.search = new URLSearchParams(params);
  const headers = {Accept:'application/json'};
  if (method!=='GET') {
    check(['POST','PUT','DELETE'].includes(method) && payload && csrfCookie, 'bad_request');
    check(globalThis.chrome?.cookies?.get,'csrf_unavailable');
    const cookie = await chrome.cookies.get({url:url.origin+'/',name:csrfCookie}).catch(()=>null);
    check(cookie?.value && !cookie.httpOnly,'csrf_unavailable');
    headers['X-Requested-With']='XMLHttpRequest';
    headers['x-csrf-token']=cookie.value;
    headers['Content-Type']='application/json';
  }
  const r = await fetch(url, {method, credentials:'include', cache:'no-store',
    redirect:'manual', signal, headers, body:method==='GET'?undefined:JSON.stringify(payload)});
  if (r.status===409 || r.status===412) throw new Error('version_conflict');
  if (r.type === 'opaqueredirect' || r.status === 401) throw new Error('login_required');
  if (r.status === 403) throw new Error('forbidden');
  if (r.status === 404) throw new Error('not_found');
  if (r.status === 429) throw new Error('rate_limited');
  check(r.ok, 'network_error');
  check(r.headers.get('content-type')?.includes('application/json'), 'login_required');
  check(r.body);
  let size = 0;
  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let raw = '';
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    size += value.length;
    if (size > 8 * 1024 * 1024) {
      await reader.cancel();
      throw new Error('too_large');
    }
    raw += decoder.decode(value, {stream:true});
  }
  try { return JSON.parse(raw + decoder.decode()); }
  catch { throw new Error('invalid_response'); }
}

export function createReader(adapters) {
  const registry = new Map(adapters.map(a => [a.name, a]));
  check(registry.size === adapters.length, 'duplicate_adapter');
  return async function read(request) {
    const deadline=Date.now()+20000;
    const signal = AbortSignal.timeout(20000);
    try {
      const {adapter,tool,args={},owner} = request;
      const system = registry.get(adapter);
      check(system, 'unknown_adapter');
      check(typeof tool === 'string' && Object.hasOwn(system.tools,tool), 'bad_request');
      const descriptor = system.tools[tool];
      check(matches(descriptor.inputSchema,args),'bad_request');
      if (!descriptor.annotations.readOnlyHint) {
        check(typeof owner === 'string' && owner.trim(), 'account_changed');
        check((args.dry_run === false) === Object.hasOwn(args,'preview_id'), 'bad_request');
        if (args.dry_run === false) check(request.writeAllowed === true, 'write_disabled');
      }
      const get = (path,params) => requestJSON(system,path,params,signal);
      const commit = !descriptor.annotations.readOnlyHint && args.dry_run===false && request.writeAllowed===true;
      const write = commit ? (method,path,payload) => requestJSON(system,path,null,signal,method,payload) : undefined;
      const account = await system.identify(get);
      check(typeof account === 'string' && account.trim(), 'login_required');
      check(owner == null || owner === account, 'account_changed');
      const data = tool === 'health_check' ? {logged_in:true} :
        await system.execute({tool,args,account,get,write,signal,deadline,writeContext:request.writeContext,writeAllowed:request.writeAllowed === true});
      check(data && typeof data === 'object' && !Array.isArray(data));
      return {adapter,owner:account,data};
    } catch (e) {
      if (signal.aborted && !['update_unconfirmed','create_unconfirmed','operation_unconfirmed','upload_unconfirmed'].includes(e?.message)) return {error:'timeout'};
      return {error:errors.has(e?.message) ? e.message : 'network_error'};
    }
  };
}
