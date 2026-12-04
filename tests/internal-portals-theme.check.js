const fs = require('fs');
const assert = require('assert');
const vm = require('vm');

console.log('Testing Internal Portals Light leafy Theme (Landing Page Theme)...');

const html = fs.readFileSync('index.html', 'utf8');

// 1. Verify CSS tokens for dark theme
console.log('--- Step 1: Checking CSS design tokens ---');
assert(html.includes(':root{--bg:#F7F9F5'), ':root must have light leafy background #F7F9F5');
assert(html.includes('--bd:#DCE5D8'), ':root must use light leafy borders #DCE5D8');
assert(html.includes('--ink:#26352A') || html.includes('--tx:#26352A'), 'Must use landing page text color #26352A');

// Verify .sp-app dark theme variables
assert(html.includes('.sp-app {'), '.sp-app definition must exist');
assert(html.includes('--bg:#F7F9F5') || html.includes('--bg: #F7F9F5'), '.sp-app must have light leafy background #F7F9F5');
assert(html.includes('--tx:#26352A') || html.includes('--tx: #26352A'), '.sp-app text must be #26352A');
assert(html.includes('--ac:#4B774F') || html.includes('--ac: #4B774F'), '.sp-app accent must be leafy green #4B774F');
assert(html.includes('color-scheme:light') || html.includes('color-scheme: light'), '.sp-app must have light leafy color-scheme');
console.log('✓ Light leafy theme variables and design tokens verified.');

// 2. Verify component dark styles
console.log('--- Step 2: Checking component light leafy styling ---');
assert(html.includes('.sp-app aside{width:272px;flex:none;background:var(--bg-aside)'), 'Sidebar must have light leafy background');
assert(html.includes('.sp-app .mn{flex:1;min-width:0;display:flex;flex-direction:column;background:var(--bg-page)'), 'Main portal view must have light leafy background');
assert(html.includes('header#tp{display:flex;align-items:center;gap:12px;padding:12px 24px;border-bottom:1px solid var(--bd);background:var(--bg-header)'), 'Header must have light leafy background');
assert(html.includes('.sp-app .card{background:var(--bg-card)'), 'Cards must have light leafy card background');
assert(html.includes('.sp-app table{width:100%;border-collapse:collapse;font-size:14px;color:#5F6F62}'), 'Tables must have light leafy-theme text color');
assert(html.includes('.sp-app th{text-align:left;font-size:12px;font-weight:700;color:var(--mu);padding:12px 14px;background:#FFFFFF'), 'Table headers must have light leafy surface');
assert(html.includes('.sp-app input,.sp-app textarea,.sp-app select{width:100%;font:inherit;color:var(--tx);background:#F7F9F5'), 'Inputs must have light leafy surface #F7F9F5');
assert(html.includes('.modal{width:100%;max-width:490px;max-height:92vh;overflow:auto;background:#FFFFFF'), 'Modals must have light leafy surface #FFFFFF');
assert(html.includes('.ov{position:fixed;inset:0;background:rgba(35,55,40,0.38)'), 'Overlay backdrop must be light leafy rgba(35,55,40,0.38)');
console.log('✓ Sidebar, header, cards, tables, inputs, and modals verified in light leafy theme.');

// 3. Verify that all 4 portals render cleanly in simulated JS environment
console.log('--- Step 3: Verifying all 4 portals render in light leafy theme ---');

function createMockEl(id = '', tag = 'div') {
  return {
    id,
    tagName: tag.toUpperCase(),
    value: '',
    checked: false,
    innerHTML: '',
    textContent: '',
    style: {},
    classList: {
      add: () => {},
      remove: () => {},
      toggle: () => {},
      contains: () => false
    },
    addEventListener: () => {},
    removeEventListener: () => {},
    setAttribute: () => {},
    getAttribute: () => null,
    focus: () => {}
  };
}

const mockApp = createMockEl('app');

const mockDom = {
  document: {
    querySelector: sel => (sel === '#app' ? mockApp : createMockEl(sel.replace('#', ''))),
    querySelectorAll: () => [],
    getElementById: id => (id === 'app' ? mockApp : createMockEl(id)),
    createElement: tag => createMockEl('', tag),
    activeElement: null,
    hidden: false,
    addEventListener: () => {},
    removeEventListener: () => {}
  },
  window: {
    addEventListener: () => {},
    removeEventListener: () => {},
    localStorage: {
      getItem: () => null,
      setItem: () => {},
      removeItem: () => {}
    },
    location: { hostname: 'localhost' }
  },
  localStorage: {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {}
  },
  performance: { now: () => 1000 },
  requestAnimationFrame: () => 1,
  cancelAnimationFrame: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  setTimeout: () => 1,
  clearTimeout: () => {},
  console: console
};

const scriptStart = html.indexOf('<script>');
const scriptEnd = html.lastIndexOf('</script>');
const scriptCode = html.slice(scriptStart + 8, scriptEnd);

const ctx = vm.createContext(mockDom);
vm.runInContext(scriptCode, ctx);

function evalInCtx(expr) {
  return vm.runInContext(expr, ctx);
}

// Test Student Portal
evalInCtx("S.scr = 'app'; S.role = 'student'; S.view = 'chat';");
const stuChat = evalInCtx("student()");
assert(stuChat.includes('class="app sp-app"'), 'Student portal must render with .sp-app');
assert(stuChat.includes('Assist You'), 'Student portal chat greeting must exist');

evalInCtx("S.view = 'docs';");
const stuDocs = evalInCtx("student()");
assert(stuDocs.includes('Documents') && stuDocs.includes('All Documents'), 'Student documents must render');

evalInCtx("S.view = 'queries';");
const stuQueries = evalInCtx("student()");
assert(stuQueries.includes('My Queries'), 'Student queries must render');

console.log('✓ Student Portal views verified.');

// Test Faculty Portal
evalInCtx("S.role = 'faculty'; S.view = 'tix';");
const facTix = evalInCtx("faculty()");
assert(facTix.includes('Faculty Tickets'), 'Faculty tickets must render');

evalInCtx("S.view = 'publish';");
const facPub = evalInCtx("faculty()");
assert(facPub.includes('Publish') && facPub.includes('PDF document'), 'Faculty publish must render');

console.log('✓ Faculty Portal views verified.');

// Test Authority Portal
evalInCtx("S.role = 'authority'; S.view = 'x';");
const authView = evalInCtx("placeholder()");
assert(authView.includes('Authority Portal'), 'Authority portal must render');

console.log('✓ Authority Portal views verified.');

// Test Management Portal
evalInCtx("S.role = 'management'; S.view = 'x';");
// Before any figure arrives the page shows loading placeholders, not zeros.
const loadingView = evalInCtx("placeholder()");
assert(loadingView.includes('mg-kpi skel') && !loadingView.includes('Questions asked'), 'Loading skeletons, not zeros, before data arrives');
evalInCtx("S.analytics = {questions_total: 3, ticket_totals: {}, gemini: {}};");
const mgmtView = evalInCtx("placeholder()");
assert(mgmtView.includes('Management Stats'), 'Management stats must render');
assert(!mgmtView.includes('University Overview'), 'University Overview must be removed');
assert(mgmtView.includes('Key figures') && mgmtView.includes('Questions asked'), 'Management key figures must render');
assert(mgmtView.includes('Gemini performance') && mgmtView.includes('Input tokens'), 'Gemini AI analytics must render');

console.log('✓ Management Portal views verified.');

console.log('\n======================================================');
console.log('ALL INTERNAL PORTALS DARK THEME TESTS PASSED PERFECTLY!');
console.log('======================================================');
