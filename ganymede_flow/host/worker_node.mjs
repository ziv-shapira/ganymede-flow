// Ganymede host worker for TypeScript / JavaScript tools (protocol v1; same messages as worker_py.py).
//
// A tool is `= ts "path/to/module:function"`: the module is looked up under each host path, trying .ts, .mts,
// .js and .mjs. The function receives ONE object holding the named arguments, so write it as
//     export function write({ path, data }: { path: string; data: string }) { ... }
// and may be async. Whatever it returns must be JSON-serializable.
//
// Run with Node 22.6+ (type stripping; the runtime adds the flag when an older 22.x/23.x needs it).
// SANDBOX: when a call carries a capability policy, the runtime starts this worker under Node's permission
// model with exactly that policy's grants (one worker per distinct policy); see node_sandbox_flags in
// ganymede_flow/host/__init__.py. Nothing in this file has to cooperate: Node itself refuses everything else.

import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';

const PROTOCOL = 1;
const protocolWrite = process.stdout.write.bind(process.stdout);
// Anything a tool prints goes to stderr, never into the protocol channel.
process.stdout.write = (...args) => process.stderr.write(...args);
console.log = console.info = console.debug = (...args) => console.error(...args);

const send = (obj) => protocolWrite(JSON.stringify({ ...obj, v: PROTOCOL }) + '\n');

let hostPaths = [];
const loaded = new Map();
const EXTENSIONS = ['.ts', '.mts', '.js', '.mjs'];

function findModule(spec) {
  const candidates = [spec, spec.replaceAll('.', '/')];
  const bases = [process.cwd(), ...hostPaths];
  for (const base of bases) {
    for (const cand of candidates) {
      for (const ext of ['', ...EXTENSIONS]) {
        const file = path.resolve(base, cand + ext);
        let isFile = false;
        try {
          isFile = fs.statSync(file).isFile();
        } catch {
          // missing, or not readable under the sandbox (ERR_ACCESS_DENIED): either way, not a candidate
        }
        if (isFile) return file;
      }
    }
  }
  throw new Error(`cannot find module "${spec}" under: ${bases.join(', ')}`);
}

async function load(target) {
  if (loaded.has(target)) return loaded.get(target);
  const idx = target.lastIndexOf(':');
  if (idx <= 0) throw new Error(`target "${target}" must look like module:function`);
  const mod = await import(pathToFileURL(findModule(target.slice(0, idx))).href);
  const name = target.slice(idx + 1);
  const fn = mod[name] ?? mod.default?.[name];
  if (typeof fn !== 'function') throw new TypeError(`${target} is not a function`);
  loaded.set(target, fn);
  return fn;
}

const ops = {
  async init(msg) {
    hostPaths = (msg.paths ?? []).map(String);
    // The runtime already starts us in the project folder; changing directory needs read access to it,
    // which a sandboxed worker deliberately does not have.
    const norm = (p) => (process.platform === 'win32' ? path.resolve(p).toLowerCase() : path.resolve(p));
    if (msg.cwd && norm(msg.cwd) !== norm(process.cwd())) {
      process.chdir(msg.cwd);
    }
    return null;
  },
  async probe(msg) {
    await load(msg.target);
    return null;
  },
  async call(msg) {
    const fn = await load(msg.target);
    const result = await fn(msg.args ?? {});
    return result === undefined ? null : result;
  },
};

const errorPayload = (e) => ({
  type: e?.name ?? 'Error',
  message: String(e?.message ?? e),
  trace: String(e?.stack ?? '').split('\n').slice(1, 7).map((s) => s.trim()),
});

send({ op: 'hello', lang: 'node', node: process.versions.node, pid: process.pid });

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
let chain = Promise.resolve();
rl.on('line', (line) => {
  chain = chain.then(async () => {
    line = line.trim();
    if (!line) return;
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      send({ id: null, ok: false, error: { type: 'ProtocolError', message: 'not valid JSON', trace: [] } });
      return;
    }
    if (msg.op === 'shutdown') process.exit(0);
    const handler = ops[msg.op];
    if (!handler) {
      send({ id: msg.id ?? null, ok: false, error: { type: 'ProtocolError', message: `unknown op ${msg.op}`, trace: [] } });
      return;
    }
    try {
      const result = await handler(msg);
      let encoded;
      try {
        encoded = JSON.stringify(result ?? null);
      } catch (e) {
        throw new TypeError(`result is not JSON-serializable: ${e.message}`);
      }
      send({ id: msg.id, ok: true, result: JSON.parse(encoded) });
    } catch (e) {
      send({ id: msg.id, ok: false, error: errorPayload(e) });
    }
  });
});
rl.on('close', () => process.exit(0));
