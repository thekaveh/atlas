// hash-owner-password.js — store a bcrypt hash of N8N_OWNER_PASSWORD for n8n (#1380).
//
// Runs in n8n-init, before n8n. n8n reads the file through
// N8N_INSTANCE_OWNER_PASSWORD_HASH_FILE. The password stays in this
// container's environment: never pass it on argv or print it.
'use strict';

const fs = require('fs');

const file = '/home/node/.n8n/atlas-owner-password.hash';
const password = process.env.N8N_OWNER_PASSWORD || '';
if (!password) {
  console.error('n8n-init: ERROR - N8N_OWNER_PASSWORD is empty.');
  process.exit(1);
}
const bcrypt = require('/usr/local/lib/node_modules/n8n/node_modules/bcryptjs');

let current = '';
try { current = fs.readFileSync(file, 'utf8').trim(); } catch (e) { /* first start */ }
if (current && bcrypt.compareSync(password, current)) {
  console.log('n8n-init: owner hash unchanged.');
  process.exit(0);
}
// No trailing newline: n8n warns at every start when it has to trim the file.
fs.writeFileSync(file + '.tmp', bcrypt.hashSync(password, 10), { mode: 0o600 });
fs.renameSync(file + '.tmp', file);
console.log('n8n-init: owner hash written.');
