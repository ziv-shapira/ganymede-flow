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
// ganymede_flow/host/__init__.py. Node itself refuses files, processes and worker threads outside them.
//
// The network is the exception: Node's --allow-net can only switch it all on or off (and Node 22 has no such
// flag), so this worker checks hosts itself, from the `net` grant in its init message (see guardNetwork). Like
// the Python worker's audit hook, that stops honest code from overreaching; it is not a boundary against code
// that sets out to escape.

import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import { syncBuiltinESMExports } from 'node:module';
import path from 'node:path';
import fs from 'node:fs';
import net from 'node:net';
import dns from 'node:dns';
import dgram from 'node:dgram';
import childProcess from 'node:child_process';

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

// ---------------------------------------------------------------- network guard
// netSpec: undefined = no policy (unrestricted); null = no network; 'all'; or a list of host patterns, matched
// like Python's fnmatch.fnmatchcase. An address is allowed when it matches a pattern, or when a lookup of an
// allowed name returned it, so `net("db.internal")` reaches db.internal by name but not 10.0.0.5 typed in.
let netSpec;
const resolved = new Set();
const patterns = new Map();

function globRegExp(pattern) {
  if (!patterns.has(pattern)) {
    let re = '';
    for (let i = 0; i < pattern.length; i++) {
      const c = pattern[i];
      if (c === '*') re += '.*';
      else if (c === '?') re += '.';
      else if (c === '[' && pattern.indexOf(']', i + 2) > 0) {
        const j = pattern.indexOf(']', i + 2);
        let body = pattern.slice(i + 1, j).replaceAll('\\', '\\\\');
        if (body.startsWith('!')) body = '^' + body.slice(1);
        re += `[${body}]`;
        i = j;
      } else re += c.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
    }
    patterns.set(pattern, new RegExp(`^${re}$`, 's'));
  }
  return patterns.get(pattern);
}

function denied(message) {
  const e = new Error(message);
  e.name = 'PermissionError';
  e.code = 'ERR_ACCESS_DENIED';
  return e;
}

function noNetwork() {
  return denied('cannot use the network: this tool call holds no net capability');
}

function checkHost(host) {
  if (netSpec === undefined || netSpec === 'all') return;
  if (netSpec === null) throw noNetwork();
  const h = String(host ?? 'localhost').replace(/^\[(.*)\]$/, '$1');
  if (resolved.has(h) || netSpec.some((p) => globRegExp(p).test(h))) return;
  throw denied(`cannot reach '${h}': this tool call holds net only for ${JSON.stringify(netSpec)} (an address ` +
    'is allowed when it matches, or when a lookup of an allowed name returned it)');
}

function checkLocalSocket(where) {
  if (netSpec === undefined || netSpec === 'all') return;
  if (netSpec === null) throw noNetwork();
  throw denied(`cannot connect to the local socket ${JSON.stringify(String(where))}: this tool call holds net ` +
    `only for ${JSON.stringify(netSpec)}`);
}

// Accepting connections needs unscoped net: a scoped grant names hosts to reach, not hosts that may connect in.
function checkListen(what) {
  if (netSpec === undefined || netSpec === 'all') return;
  if (netSpec === null) throw noNetwork();
  throw denied(`cannot listen with ${what}: this tool call holds net only for ${JSON.stringify(netSpec)}, and ` +
    'accepting connections needs unscoped net');
}

function remember(result) {
  for (const r of Array.isArray(result) ? result : [result]) {
    const address = typeof r === 'string' ? r : r?.address;
    if (typeof address === 'string') resolved.add(address);
  }
}

const LOOKUPS = /^(lookup|lookupService|reverse|resolve\w*)$/;

function guardLookups(target, promises) {
  for (const name of Object.getOwnPropertyNames(target)) {
    const original = target[name];
    if (!LOOKUPS.test(name) || typeof original !== 'function') continue;
    target[name] = function (...args) {
      // Looking up an address that is already an IP (dgram binding to 0.0.0.0, say) does no network I/O, so
      // it is not checked; nor is it remembered, so it never opens the way to that address. Connecting to it
      // is checked as usual.
      if (name === 'lookup' && net.isIP(String(args[0] ?? ''))) return original.apply(this, args);
      checkHost(args[0]);
      if (name !== 'lookup') return original.apply(this, args);
      if (promises) return original.apply(this, args).then((r) => (remember(r), r));
      const cb = args.findLastIndex((a) => typeof a === 'function');
      if (cb >= 0) {
        const done = args[cb];
        args[cb] = (err, address, ...rest) => {
          if (!err) remember(address);
          return done(err, address, ...rest);
        };
      }
      return original.apply(this, args);
    };
  }
}

function guardNetwork(spec) {
  netSpec = spec;
  const connect = net.Socket.prototype.connect;      // net, tls, http(s), http2, fetch and WebSocket all end here
  net.Socket.prototype.connect = function (...args) {
    const first = Array.isArray(args[0]) ? args[0][0] : args[0];     // Node passes [options, cb] internally
    if (first !== null && typeof first === 'object') {
      if (first.path != null) checkLocalSocket(first.path);
      else checkHost(first.host ?? first.hostname);
    } else if (typeof first === 'string' && Number.isNaN(Number(first))) {
      checkLocalSocket(first);                       // connect(path): a Unix socket or Windows named pipe
    } else {
      checkHost(typeof args[1] === 'string' ? args[1] : undefined);
    }
    return connect.apply(this, args);
  };
  const listen = net.Server.prototype.listen;          // net, http(s) and http2 servers all end here
  net.Server.prototype.listen = function (...args) {
    checkListen('a server');
    return listen.apply(this, args);
  };
  const send = dgram.Socket.prototype.send;          // send(msg, [offset, length,] port, [address], [cb])
  dgram.Socket.prototype.send = function (...args) {
    const withOffset = typeof args[1] === 'number' && typeof args[2] === 'number' && args.length >= 4 &&
      typeof args[3] !== 'function';
    const port = withOffset ? args[3] : args[1];
    if (port !== undefined && typeof port !== 'function') {    // otherwise the socket was connected (checked then)
      const address = withOffset ? args[4] : args[2];
      checkHost(typeof address === 'string' ? address : undefined);
    } else if (netSpec === null) {
      throw noNetwork();
    }
    return send.apply(this, args);
  };
  const udpConnect = dgram.Socket.prototype.connect;
  dgram.Socket.prototype.connect = function (port, address, ...rest) {
    checkHost(typeof address === 'string' ? address : undefined);
    return udpConnect.call(this, port, address, ...rest);
  };
  const bind = dgram.Socket.prototype.bind;          // bind(port, [address], [cb]) or bind(options, [cb])
  dgram.Socket.prototype.bind = function (...args) {
    const first = args[0];
    const port = first !== null && typeof first === 'object' ? first.port : typeof first === 'function' ? 0 : first;
    if (netSpec === null) throw noNetwork();
    if (Number(port ?? 0) !== 0) checkListen(`UDP port ${port}`);   // port 0: a client's own, picked by the system
    return bind.apply(this, args);
  };
  guardLookups(dns, false);
  guardLookups(dns.Resolver.prototype, false);
  guardLookups(dns.promises, true);
  guardLookups(dns.promises.Resolver.prototype, true);
  syncBuiltinESMExports();                           // so `import { lookup } from 'node:dns'` sees the guards too
}

// ---------------------------------------------------------------- process guard
// --allow-child-process lets a tool start any program, so for a scoped `shell` grant (`shell("git")`) this worker
// checks which one, by the rules of program_allowed in worker_py.py: a pattern without a slash is a program
// name found on PATH (not a copy elsewhere, like ./git); one with a slash is a path pattern in the project.
let shellSpec;
const WINDOWS = process.platform === 'win32';
const systemShell = () => (WINDOWS ? process.env.ComSpec || 'cmd.exe' : '/bin/sh');

function programName(file) {
  let name = path.basename(file);
  if (WINDOWS) {
    name = name.toLowerCase();
    const ext = path.extname(name);
    if (['.exe', '.cmd', '.bat', '.com'].includes(ext)) name = name.slice(0, -ext.length);
  }
  return name;
}

function samePath(a, b) {
  const norm = (p) => (WINDOWS ? path.resolve(p).toLowerCase() : path.resolve(p));
  return norm(a) === norm(b);
}

function programAllowed(file) {
  const name = programName(file);
  const folder = path.dirname(file) === '.' && !/[\\/]/.test(file) ? '' : path.dirname(file);
  const pathDirs = (process.env.PATH ?? '').split(path.delimiter).filter(Boolean);
  for (const pattern of shellSpec) {
    if (/[\\/]/.test(pattern)) {
      const full = path.resolve(file).replaceAll('\\', '/');
      const pat = path.resolve(pattern).replaceAll('\\', '/');
      if (globRegExp(WINDOWS ? pat.toLowerCase() : pat).test(WINDOWS ? full.toLowerCase() : full)) return true;
    } else if (globRegExp(WINDOWS ? pattern.toLowerCase() : pattern).test(name)) {
      if (folder) {
        if (pathDirs.some((d) => samePath(d, folder))) return true;
      } else if (!(WINDOWS && ['', '.exe', '.cmd', '.bat', '.com'].some((s) => {
        try { return fs.statSync(path.resolve(name + s)).isFile(); } catch { return false; }
      }))) {
        return true;                                 // Windows would run a copy in this folder before PATH's
      }
    }
  }
  return false;
}

function checkProgram(file, viaShell) {
  if (shellSpec === undefined || shellSpec === 'all') return;
  if (shellSpec === null) throw denied('cannot start a subprocess: this tool call holds no shell capability');
  const program = viaShell ? (typeof viaShell === 'string' ? viaShell : systemShell()) : String(file ?? '');
  if (programAllowed(program)) return;
  throw denied(`cannot start ${JSON.stringify(program)}: this tool call holds shell only for ` +
    `${JSON.stringify(shellSpec)}` + (viaShell ? ' (a command run through a shell needs the shell in the scope ' +
    'too, since the shell can start anything)' : ''));
}

const optionsOf = (args) => args.find((a, i) => i > 0 && a !== null && typeof a === 'object' && !Array.isArray(a));

function guardProcesses(spec) {
  shellSpec = spec;
  const wrap = (name, check) => {
    const original = childProcess[name];
    childProcess[name] = function (...args) {
      check(args);
      return original.apply(this, args);
    };
  };
  // exec(command): always through a shell. spawn and execFile: the file, or the shell when `shell` is set.
  for (const name of ['exec', 'execSync']) wrap(name, (args) => checkProgram(args[0], optionsOf(args)?.shell || true));
  for (const name of ['spawn', 'spawnSync', 'execFile', 'execFileSync']) {
    wrap(name, (args) => checkProgram(args[0], optionsOf(args)?.shell));
  }
  wrap('fork', (args) => checkProgram(optionsOf(args)?.execPath ?? process.execPath));
  syncBuiltinESMExports();
}

const ops = {
  async init(msg) {
    hostPaths = (msg.paths ?? []).map(String);
    if ('net' in msg) guardNetwork(msg.net);         // only sandboxed workers get a `net` grant
    if ('shell' in msg) guardProcesses(msg.shell);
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
    resolved.clear();                                // what earlier calls looked up is not this call's to reach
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
