#!/usr/bin/env node
/*
 * seed-workflows.js — Atlas consumer n8n workflow seeding (#412).
 *
 * Runs in the Atlas-owned `n8n-seed` container (the n8n image, so it has the
 * `n8n` CLI + node + the n8n schema). All HTTP is done with node's http/https
 * (NOT wget): the n8n image is Alpine/BusyBox and its wget has no `--method`,
 * so a shell `wget --method=POST` would silently fail every API call.
 *
 * Flow (after n8n is healthy):
 *   1. `n8n import:workflow` each normalized file — idempotent upsert keyed by
 *      the Atlas-namespaced `seed_id` (can't collide with a user/stack workflow).
 *   2. Activate active workflows via the public API when N8N_API_KEY is set
 *      (registers the production webhook on the RUNNING instance, no restart).
 *   3. Reconcile: delete any `atlas-consumer-*` workflow no longer declared
 *      (a since-removed manifest entry) so removal doesn't orphan a live webhook.
 *
 * Best-effort: a per-workflow failure is logged + isolated and NEVER fails the
 * stack launch (exit 0), so one bad consumer workflow can't abort `compose up
 * --wait`. Secrets: workflow bodies are never printed — only ids/paths/statuses.
 *
 * `--probe` (#2254) runs none of the steps above. Atlas calls it after the
 * post-seed n8n restart. It checks every webhook that declares `probe: true`:
 * the declared workflow must own the route, and the call must return
 * `expect_status`. It exits 1 when a check fails, and that fails the start.
 */
'use strict';

const fs = require('fs');
const { spawnSync } = require('child_process');
const { URL } = require('url');

const PLAN = process.env.N8N_SEED_PLAN || '/consumer-workflows/plan.json';
const BASE = (process.env.N8N_SEED_BASE_URL || 'http://n8n:5678').replace(/\/+$/, '');
const KEY = process.env.N8N_API_KEY || '';
const EXPORT_FILE = '/tmp/atlas-n8n-export.json';
// n8n registers production webhooks shortly after it reports ready.
const REGISTRATION_WAIT_MS = 60000;

function positiveMilliseconds(name, fallback) {
  const value = Number.parseInt(process.env[name] || '', 10);
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

const HTTP_TIMEOUT_MS = positiveMilliseconds('N8N_SEED_HTTP_TIMEOUT_MS', 10000);
const COMMAND_TIMEOUT_MS = positiveMilliseconds('N8N_SEED_COMMAND_TIMEOUT_MS', 120000);
const MAX_RESPONSE_BYTES = positiveMilliseconds('N8N_SEED_MAX_RESPONSE_BYTES', 1048576);

const log = (m) => console.log('n8n-seed: ' + m);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function request(method, path, opts) {
  opts = opts || {};
  return new Promise((resolve) => {
    let settled = false;
    let deadlineTimer;
    let response;
    const finish = (result) => {
      if (!settled) {
        settled = true;
        if (deadlineTimer) clearTimeout(deadlineTimer);
        resolve(result);
      }
    };
    let u;
    try {
      u = new URL(BASE + path);
    } catch (e) {
      finish({ status: 0, body: '' });
      return;
    }
    const lib = u.protocol === 'https:' ? require('https') : require('http');
    const headers = Object.assign({}, opts.headers || {});
    if (opts.body) headers['content-length'] = Buffer.byteLength(opts.body);
    const req = lib.request(
      { method, hostname: u.hostname, port: u.port, path: u.pathname + u.search, headers },
      (res) => {
        response = res;
        const chunks = [];
        let received = 0;
        const declared = Number.parseInt(res.headers['content-length'] || '', 10);
        if (Number.isFinite(declared) && declared > MAX_RESPONSE_BYTES) {
          res.destroy(new Error('n8n seed HTTP response exceeded byte limit'));
          finish({ status: 0, body: '' });
          return;
        }
        res.on('data', (c) => {
          received += c.length;
          if (received > MAX_RESPONSE_BYTES) {
            res.destroy(new Error('n8n seed HTTP response exceeded byte limit'));
            finish({ status: 0, body: '' });
            return;
          }
          chunks.push(c);
        });
        res.on('end', () => finish({
          status: res.statusCode || 0,
          body: Buffer.concat(chunks, received).toString('utf8'),
        }));
        res.on('error', () => finish({ status: 0, body: '' }));
      }
    );
    const timeoutMs = opts.timeoutMs || HTTP_TIMEOUT_MS;
    const timeoutError = () => new Error('n8n seed HTTP request timed out');
    deadlineTimer = setTimeout(() => {
      if (response) response.destroy(timeoutError());
      req.destroy(timeoutError());
      finish({ status: 0, body: '' });
    }, timeoutMs);
    req.setTimeout(timeoutMs, () => {
      req.destroy(new Error('n8n seed HTTP request timed out'));
    });
    req.on('error', () => finish({ status: 0, body: '' }));
    if (opts.body) req.write(opts.body);
    req.end();
  });
}

const ok = (s) => s >= 200 && s < 300;
const authHeaders = () => ({ 'X-N8N-API-KEY': KEY, 'accept': 'application/json' });

async function waitHealthy(timeoutMs, path) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const remaining = deadline - Date.now();
    if (remaining <= 0) return false;
    const r = await request('GET', path || '/healthz', {
      timeoutMs: Math.min(HTTP_TIMEOUT_MS, remaining),
    });
    if (ok(r.status)) return true;
    const pause = Math.min(5000, deadline - Date.now());
    if (pause <= 0) return false;
    await sleep(pause);
  }
}

function runCommand(command, args, timeoutMs) {
  return spawnSync(command, args, {
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: timeoutMs || COMMAND_TIMEOUT_MS,
    killSignal: 'SIGKILL',
  });
}

// One line on why an n8n command failed. n8n 2.48.7 logs its errors to stdout,
// so add the last line there. Earlier lines can hold workflow content.
function failureDetail(res) {
  const line = (text) => text.replace(/\s+/g, ' ').trim().slice(0, 500) || 'empty';
  const lastLine = String(res.stdout || '').trim().split('\n').pop();
  const code = res.status ?? res.error?.code ?? res.signal;
  return `exit ${code}; stderr: ${line(String(res.stderr || ''))}; last n8n message: ${line(lastLine)}`;
}

function effectiveActive(wf) {
  if (wf.active === 'true') return true;
  if (wf.active === 'false') return false;
  // fromJson: read the normalized file's own active flag.
  try {
    return !!JSON.parse(fs.readFileSync(wf.file, 'utf8')).active;
  } catch (e) {
    return false;
  }
}

async function removeOrphan(workflowId) {
  const encoded = encodeURIComponent(workflowId);
  const deactivate = await request('POST', `/api/v1/workflows/${encoded}/deactivate`, {
    headers: authHeaders(),
  });
  if (!ok(deactivate.status)) {
    log(`WARN - orphan '${workflowId}' deactivation returned HTTP ${deactivate.status || 'none'}`);
  }
  const deleted = await request('DELETE', `/api/v1/workflows/${encoded}`, {
    headers: authHeaders(),
  });
  if (!ok(deleted.status)) {
    log(`WARN - orphan '${workflowId}' deletion returned HTTP ${deleted.status || 'none'}; workflow remains unreconciled`);
    return false;
  }
  log(`✓ reconciled: removed orphaned workflow '${workflowId}'`);
  return true;
}

async function listWorkflowIds() {
  // Keep only the IDs needed for cleanup, and return only a complete inventory.
  const ids = new Set();
  const seenCursors = new Set();
  let cursor = '';
  for (let guard = 0; guard < 1000; guard++) {
    const q = '/api/v1/workflows?limit=250' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : '');
    const page = await request('GET', q, { headers: authHeaders() });
    if (!ok(page.status)) {
      log(`WARN - could not list workflows for reconcile (HTTP ${page.status || 'none'}); orphans not cleaned this run`);
      return null;
    }
    let body;
    try {
      body = JSON.parse(page.body);
    } catch (e) {
      throw new Error('n8n returned malformed workflow JSON');
    }
    if (!body || typeof body !== 'object' || !Array.isArray(body.data)) {
      throw new Error('n8n returned an invalid workflow inventory');
    }
    const nextCursor = body.nextCursor;
    if (nextCursor != null && typeof nextCursor !== 'string') {
      throw new Error('n8n returned an invalid workflow cursor');
    }
    for (const entry of body.data) {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)
          || typeof entry.id !== 'string' || !entry.id.trim()) {
        throw new Error('n8n returned an invalid workflow ID');
      }
      try {
        encodeURIComponent(entry.id);
      } catch (e) {
        throw new Error('n8n returned an invalid workflow ID');
      }
      ids.add(entry.id);
    }
    if (!nextCursor) return ids;
    if (seenCursors.has(nextCursor)) throw new Error('n8n returned a repeated cursor');
    seenCursors.add(nextCursor);
    cursor = nextCursor;
  }
  throw new Error('n8n workflow pagination exceeded 1000 pages');
}

async function main() {
  if (!fs.existsSync(PLAN)) {
    log('no plan at ' + PLAN + ' — nothing to seed');
    return;
  }
  let plan;
  try {
    plan = JSON.parse(fs.readFileSync(PLAN, 'utf8'));
  } catch (e) {
    log('ERROR - could not parse plan ' + PLAN + ': ' + e.message);
    return;
  }
  const workflows = plan.workflows || [];
  const namespace = plan.namespace || 'atlas-consumer-';

  log('waiting for n8n at ' + BASE + '/healthz ...');
  if (!(await waitHealthy(300000))) {
    log('ERROR - n8n not healthy after 300s; skipping seeding (stack not aborted)');
    return;
  }
  log('n8n is healthy. seeding ' + workflows.length + ' consumer workflow(s).');

  let imported = 0;
  let failed = 0;
  for (const wf of workflows) {
    if (!fs.existsSync(wf.file)) {
      log(`ERROR - workflow '${wf.id}' (owner=${wf.consumer}) file missing: ${wf.file} — skipping`);
      failed++;
      continue;
    }
    // Idempotent upsert keyed by the namespaced seed_id baked into the file.
    const res = runCommand('n8n', ['import:workflow', '--input=' + wf.file]);
    if (res.status === 0) {
      log(`✓ imported '${wf.id}' (owner=${wf.consumer})`);
      imported++;
    } else {
      log(`ERROR - import failed for '${wf.id}' (owner=${wf.consumer}, file=${wf.file}): ${failureDetail(res)}. Other workflows are unaffected`);
      failed++;
      continue;
    }

    if (effectiveActive(wf)) {
      if (KEY) {
        const a = await request('POST', `/api/v1/workflows/${encodeURIComponent(wf.seed_id)}/activate`, {
          headers: authHeaders(),
        });
        if (ok(a.status)) {
          log(`✓ activated '${wf.id}' via API (production webhook registered)`);
        } else {
          log(`WARN - activation of '${wf.id}' returned HTTP ${a.status || 'none'}; production webhook NOT registered`);
        }
      } else {
        // No API key: n8n CE can't activate over the public API. Persist
        // active=true via the CLI (publish:workflow) — n8n's production webhook
        // is only registered when the SERVER (re)starts (empirically verified on
        // n8nio/n8n:2.28.2 and 2.48.7: publish sets active=true in the DB but the running
        // server ignores it until restart), so Atlas restarts n8n once after
        // seeding (_reactivate_n8n_if_needed) to register it with no consumer action.
        const pub = runCommand('n8n', ['publish:workflow', '--id=' + wf.seed_id]);
        if (pub.status === 0) {
          log(`✓ '${wf.id}' set active via CLI (publish:workflow); Atlas restarts n8n post-seed to register the production webhook (no N8N_API_KEY)`);
        } else {
          log(`WARN - CLI activation (publish:workflow) of '${wf.id}' failed; imported but inactive`);
        }
      }
    }
  }

  // Reconcile removed workflows (Atlas owns the atlas-consumer-* id namespace).
  if (KEY) {
    const declared = new Set(workflows.map((w) => w.seed_id));
    // The n8n public API caps limit at 250 and paginates the rest via
    // nextCursor. Follow every page — a partial (first-page-only) list would
    // silently miss orphans on instances with >250 total workflows.
    let all;
    try {
      all = await listWorkflowIds();
    } catch (e) {
      log(`WARN - could not list workflows for reconcile (${e.message}); orphans not cleaned this run`);
    }
    if (all) {
      for (const id of all) {
        if (id.startsWith(namespace) && !declared.has(id)) {
          await removeOrphan(id);
        }
      }
    }
  } else {
    log('note: N8N_API_KEY unset — cannot reconcile removed workflows; orphaned atlas-consumer-* workflows persist until a key is set');
  }

  log(`seed summary: imported=${imported} failed=${failed}`);
}

// n8n strips one leading and one trailing slash from a webhook path.
const trimSlashes = (path) => String(path).replace(/^\//, '').replace(/\/$/, '');

function exportWorkflows() {
  try {
    const res = runCommand('n8n', ['export:workflow', '--all', '--output=' + EXPORT_FILE]);
    if (res.status !== 0) throw new Error('n8n export:workflow failed: ' + failureDetail(res));
    return JSON.parse(fs.readFileSync(EXPORT_FILE, 'utf8'));
  } finally {
    fs.rmSync(EXPORT_FILE, { force: true });
  }
}

// Map 'GET some/path' to the ids of every workflow with that webhook node.
function routeOwners(workflows) {
  const owners = new Map();
  for (const workflow of workflows) {
    for (const node of workflow.nodes || []) {
      if (node.type !== 'n8n-nodes-base.webhook') continue;
      const parameters = node.parameters || {};
      // A node that accepts several methods stores them as a list.
      for (const method of [].concat(parameters.httpMethod || 'GET')) {
        const route = `${method} ${trimSlashes(parameters.path || '')}`;
        owners.set(route, (owners.get(route) || new Set()).add(workflow.id));
      }
    }
  }
  return owners;
}

function ownsRoute(wf, p, owners) {
  const route = `${p.method} ${trimSlashes(p.path.replace(/^\/webhook\//, ''))}`;
  const holders = owners.get(route) || new Set();
  const others = [...holders].filter((id) => id !== wf.seed_id);
  if (others.length) {
    log(`ERROR - webhook ${p.method} ${p.path} is declared for workflow '${wf.seed_id}' but is also in '${others.join("', '")}'; delete the other workflow or change its path`);
  } else if (!holders.size) {
    log(`ERROR - workflow '${wf.seed_id}' has no webhook node for ${p.method} ${p.path}`);
  }
  return holders.size > 0 && !others.length;
}

async function callWebhook(p, deadline) {
  for (;;) {
    const r = await request(p.method, p.path);
    // Retry only n8n's own "not registered" answer: no workflow ran for it. A
    // HEAD answer has no body to tell the two kinds of 404 apart.
    const unregistered = r.status === 404 && p.expect_status !== 404
      && (p.method === 'HEAD' || /webhook.* is not registered/.test(r.body));
    if (!unregistered || Date.now() >= deadline) return r.status;
    await sleep(2000);
  }
}

async function probe() {
  const plan = JSON.parse(fs.readFileSync(PLAN, 'utf8'));
  const targets = (plan.workflows || []).flatMap(
    (wf) => (wf.webhooks || []).filter((p) => p.probe).map((p) => ({ wf, p })));
  // /healthz answers before the migrations finish, and until then every route
  // returns 200 with a "starting up" text. /healthz/readiness does not.
  if (!(await waitHealthy(300000, '/healthz/readiness'))) {
    throw new Error('n8n not ready after 300s; no webhook was probed');
  }
  const owners = routeOwners(exportWorkflows());
  const deadline = Date.now() + REGISTRATION_WAIT_MS;
  let failed = 0;
  for (const { wf, p } of targets) {
    // Never call a route that another workflow may answer.
    if (!ownsRoute(wf, p, owners)) {
      failed++;
      continue;
    }
    const status = await callWebhook(p, deadline);
    const result = `workflow '${wf.seed_id}' webhook ${p.method} ${p.path} returned ${status || 'none'}`;
    if (status === p.expect_status) {
      log(`✓ ${result}`);
    } else {
      failed++;
      const limits = status ? '' : ` (limits: N8N_SEED_HTTP_TIMEOUT_MS=${HTTP_TIMEOUT_MS}, N8N_SEED_MAX_RESPONSE_BYTES=${MAX_RESPONSE_BYTES})`;
      log(`ERROR - ${result}, expected ${p.expect_status}${limits}`);
    }
  }
  log(`probe summary: passed=${targets.length - failed} failed=${failed}`);
  return failed === 0;
}

module.exports = { removeOrphan, request, runCommand, waitHealthy };

if (require.main === module && process.argv.includes('--probe')) {
  probe()
    .then((passed) => process.exit(passed ? 0 : 1))
    .catch((e) => {
      log('ERROR - webhook probe: ' + (e && e.message ? e.message : e));
      process.exit(1);
    });
} else if (require.main === module) {
  main()
    .then(() => process.exit(0))
    .catch((e) => {
      log('ERROR - ' + (e && e.message ? e.message : e));
      // Best-effort: never abort the stack launch on a seeding error.
      process.exit(0);
    });
}
