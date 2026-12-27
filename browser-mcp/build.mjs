// Generate the exact host permissions and stdio schemas from the same adapter definitions.
import {readdir,readFile,writeFile} from 'node:fs/promises';
import {define} from './extension/framework.mjs';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

export async function build(root, verify=false) {
  const files = (await readdir(new URL('extension/adapters/',root))).filter(f=>f.endsWith('.mjs')).sort();
  if (!files.length) throw Error('No adapters');
  const manifest = JSON.parse(await readFile(new URL('manifest.base.json',root),'utf8'));
  const catalog = {};
  const imports = ["import {createReader,define} from './framework.mjs';"];
  const items = [];
  const hosts = new Set();
  const published = new Set();
  for (const file of files) {
    const name = file.slice(0,-4);
    if (!/^[a-z][a-z0-9_]{0,47}$/.test(name)) throw Error('Invalid adapter filename: '+file);
    const {default:source} = await import(new URL('extension/adapters/'+file,root));
    const adapter = define(name, source);
    const origin = new URL(adapter.base).origin;
    hosts.add(origin+'/*');
    if (adapter.csrfCookie && !manifest.permissions.includes('cookies')) {
      manifest.permissions.push('cookies');
    }
    if (adapter.uploadPage) {
      const {path,query}=adapter.uploadPage;
      if (!/^\/(?:\*\/)*\*$/.test(path) || !/^[a-z_]+$/.test(query)) throw Error('Invalid upload page');
      const script=name+'-upload.js';
      await readFile(new URL('extension/'+script,root),'utf8');
      if (!manifest.permissions.includes('tabGroups')) manifest.permissions.push('tabGroups');
      (manifest.content_scripts??=[]).push({
        matches:[origin+path], include_globs:[origin+path+'?'+query+'=*'],
        js:[script],run_at:'document_start',all_frames:false
      });
    }
    catalog[name] = Object.entries(adapter.tools).map(([name, desc]) => ({name,...desc}));
    for (const tool of Object.keys(adapter.tools)) {
      const key = name+'_'+tool;
      if (published.has(key)) throw Error('Duplicate MCP tool: '+key);
      published.add(key);
    }
    imports.push("import a_"+name+" from './adapters/"+file+"';");
    items.push("  define('"+name+"', a_"+name+")");
  }
  manifest.host_permissions = [...hosts].sort();
  const registry = imports.join('\n')+"\n\nexport const read = createReader([\n"+items.join(',\n')+"\n]);\n";
  const outputs = {
    'extension/registry.mjs':registry,
    'extension/manifest.json':JSON.stringify(manifest,null,2)+'\n',
    'catalog.json':JSON.stringify(catalog,null,2)+'\n'
  };
  for (const [name,value] of Object.entries(outputs)) {
    const url = new URL(name,root);
    if (verify) {
      if (await readFile(url,'utf8') !== value) throw Error('Rebuild required: '+name);
    } else {
      await writeFile(url,value);
    }
  }
  return {manifest,catalog};
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const {manifest,catalog} = await build(new URL('./',import.meta.url),process.argv.includes('--check'));
  for (const [name,tools] of Object.entries(catalog)) console.log(name,tools.length,'tools');
  console.log('Chrome hosts:',manifest.host_permissions.join(', '));
}
