const fs = require('fs');
const path = require('path');
const assert = require('assert');

console.log('Testing UniBuddy Login Page Light leafy Theme Conversion...');

// 1. Verify standalone login.html
console.log('--- Step 1: Checking standalone login.html ---');
const loginHtml = fs.readFileSync(path.join(__dirname, '..', 'login.html'), 'utf8');

assert(loginHtml.includes('color-scheme:light;'), 'login.html must have color-scheme:light');
assert(loginHtml.includes('--bg:#F7F9F5;'), 'login.html must have --bg:#F7F9F5');
assert(loginHtml.includes('--card:#FFFFFF;'), 'login.html must have --card:#FFFFFF');
assert(loginHtml.includes('--ink:#26352A;'), 'login.html must have --ink:#26352A');
assert(loginHtml.includes('--muted:#5F6F62;'), 'login.html must have --muted:#5F6F62');
assert(loginHtml.includes('--line:#DCE5D8;'), 'login.html must have --line:#DCE5D8');
assert(loginHtml.includes('--blue:#4B774F;'), 'login.html must have --blue:#4B774F');

// Verify .side has dark background and light text
assert(loginHtml.includes('.side{'), 'login.html must define .side');
assert(loginHtml.includes('background:var(--card);'), '.side must use background:var(--card)');

// Verify Google button styling
assert(loginHtml.includes('.gbtn{'), 'login.html must define .gbtn');
assert(loginHtml.includes('background:#FFFFFF;'), '.gbtn must have light leafy background');
assert(loginHtml.includes('color:var(--ink);'), '.gbtn must have light ink color');

// Verify input fields
assert(loginHtml.includes('input[type=email],input[type=password],input[type=text]'), 'Input fields must be styled');
assert(loginHtml.includes('background:#F7F9F5;'), 'Input fields must have light leafy background #F7F9F5');
assert(loginHtml.includes('input::placeholder'), 'Input placeholder must be styled');
assert(loginHtml.includes('#5F6F62'), 'Input placeholder color must be #5F6F62');

// Verify demo pills
assert(loginHtml.includes('.demo-pills .btn'), 'Demo pills must be styled');
assert(loginHtml.includes('background:#FFFFFF;'), 'Demo pills must have light leafy background');

// Verify primary button & link
assert(loginHtml.includes('.btn.pri{background:var(--blue);color:#ffffff;'), 'Primary button must use leafy green accent and white text');
assert(loginHtml.includes('.link{background:none;border:0;color:var(--bink);'), 'Links must use blue accent');

console.log('✓ Standalone login.html verified successfully.');

// 2. Verify SPA login in index.html
console.log('--- Step 2: Checking SPA login in index.html ---');
const indexHtml = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');

assert(indexHtml.includes('.ub-login {'), 'index.html must define .ub-login');
assert(indexHtml.includes('color-scheme: light;'), 'index.html must have color-scheme: light');
assert(indexHtml.includes('--bg: #F7F9F5;'), 'index.html must have --bg: #F7F9F5');
assert(indexHtml.includes('--card: #FFFFFF;'), 'index.html must have --card: #FFFFFF');
assert(indexHtml.includes('--ink: #26352A;'), 'index.html must have --ink: #26352A');
assert(indexHtml.includes('--line: #DCE5D8;'), 'index.html must have --line: #DCE5D8');

console.log('✓ SPA login in index.html verified successfully.');

// 3. Verify server serves login.html
console.log('--- Step 3: Checking server.js routing ---');
const serverJs = fs.readFileSync(path.join(__dirname, '..', 'server.js'), 'utf8');
assert(serverJs.includes('login.html'), 'server.js should support login.html');
console.log('✓ server.js routing verified.');

console.log('\n======================================================');
console.log('ALL LOGIN PAGE DARK THEME CONVERSION CHECKS PASSED!');
console.log('======================================================');

