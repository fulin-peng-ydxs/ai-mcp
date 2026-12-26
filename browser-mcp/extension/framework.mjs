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
    check(namePattern.test(key) && item.description && item.annotations?.readOnlyHint === true &&
      additionalProperties === false && required.every(k => Object.hasOwn(properties,k)), 'bad_adapter');
    for (const [arg,spec] of Object.entries(properties)) {
      check(namePattern.test(arg) && ['integer','string','boolean'].includes(spec.type), 'bad_adapter');
      if (spec.type === 'integer') {
        check(Number.isSafeInteger(spec.minimum) && Number.isSafeInteger(spec.maximum) &&
          spec.minimum <= spec.maximum, 'bad_adapter');
      }
      if (spec.type === 'string') {
        check(Number.isInteger(spec.maxLength) && spec.maxLength > 0 &&
          spec.maxLength <= 4096, 'bad_adapter');
        if (spec.pattern) new RegExp(spec.pattern);
      }
    }
  }
  return {...adapter, name, tools};
}

function validate({properties,required}, args) {
  check(args && typeof args === 'object' && !Array.isArray(args) &&
    required.every(k => Object.hasOwn(args,k)), 'bad_request');
  for (const [key,value] of Object.entries(args)) {
    check(Object.hasOwn(properties,key), 'bad_request');
    const spec = properties[key];
    if (spec.type === 'integer') {
      check(Number.isSafeInteger(value) && value >= spec.minimum && value <= spec.maximum, 'bad_request');
    } else if (spec.type === 'boolean') {
      check(typeof value === 'boolean', 'bad_request');
    } else {
      check(typeof value === 'string' && value.trim() && [...value].length <= spec.maxLength &&
        (!spec.pattern || new RegExp(spec.pattern).test(value)), 'bad_request');
    }
  }
}

const errors = new Set(['login_required','forbidden','not_found','rate_limited',
  'invalid_response','account_changed','bad_request','out_of_scope','too_large',
  'timeout','unsupported_format','network_error','unknown_adapter','adapter_mismatch']);

async function getJSON(base, path, params, signal) {
  // Only literal relative path segments. All variable query values go through URLSearchParams.
  check(typeof path === 'string' && path.split('/').every(s =>
    /^[A-Za-z0-9_.~-]+$/.test(s) && s !== '.' && s !== '..'), 'bad_request');
  const url = new URL(path,base);
  check(url.href.startsWith(base), 'out_of_scope');
  if (params) url.search = new URLSearchParams(params);
  const r = await fetch(url, {method:'GET', credentials:'include', cache:'no-store',
    redirect:'manual', signal, headers:{Accept:'application/json'}});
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
    const signal = AbortSignal.timeout(20000);
    try {
      const {adapter,tool,args={},owner} = request;
      const system = registry.get(adapter);
      check(system, 'unknown_adapter');
      check(typeof tool === 'string' && Object.hasOwn(system.tools,tool), 'bad_request');
      validate(system.tools[tool].inputSchema,args);
      const get = (path,params) => getJSON(system.base,path,params,signal);
      const account = await system.identify(get);
      check(typeof account === 'string' && account.trim(), 'login_required');
      check(owner == null || owner === account, 'account_changed');
      const data = tool === 'health_check' ? {logged_in:true} :
        await system.execute({tool,args,account,get});
      check(data && typeof data === 'object' && !Array.isArray(data));
      return {adapter,owner:account,data};
    } catch (e) {
      return {error:signal.aborted ? 'timeout' : errors.has(e?.message) ? e.message : 'network_error'};
    }
  };
}
