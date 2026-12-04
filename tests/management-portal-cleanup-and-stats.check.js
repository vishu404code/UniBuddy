const fs = require('fs');
const path = require('path');
const assert = require('assert');
const vm = require('vm');

console.log('--- Running Management Portal & Authority Portal Verification ---');

const htmlPath = path.join(__dirname, '..', 'index.html');
const html = fs.readFileSync(htmlPath, 'utf8');

// 1. Static checks on HTML and Configs
console.log('Checking static HTML definitions...');

// Management navigation config
assert(html.includes("management: {"), 'Management role configuration should exist in UNIFIED_ROLES_CONFIG');
const mgmtConfigMatch = html.match(/management:\s*\{[\s\S]*?nav:\s*\[([\s\S]*?)\]\s*\}/);
assert(mgmtConfigMatch, 'Management nav configuration must be parseable');
const mgmtNavContent = mgmtConfigMatch[1];

assert(!mgmtNavContent.includes("'tix'"), 'Tickets section must be removed from Management nav');
assert(!mgmtNavContent.includes("'docs'"), 'Documents section must be removed from Management nav');
assert(!mgmtNavContent.includes("'ann'"), 'Announcements section must be removed from Management nav');
assert(!mgmtNavContent.includes("'help'"), 'Help & Support section must be removed from Management nav');

assert(mgmtNavContent.includes("'x'"), 'Management Stats overview (x) must be present in Management nav');
assert(mgmtNavContent.includes("'profile'"), 'Profile must be present in Management nav');
assert(mgmtNavContent.includes("'settings'"), 'Settings must be present in Management nav');
console.log('✓ Management nav config verified (Tickets, Docs, Announcements, Help & Support removed).');

// Management notification bell removal
assert(html.includes("role === 'management' ? '' : `<div class=\"bw\">"), 'Notification bell must be removed for management in portalHeader');
console.log('✓ Notification bell icon/section successfully removed for Management in portalHeader.');

// Management Avatar and Circular CSS
assert(html.includes("const mgmtAvatar = () =>"), 'mgmtAvatar function must be defined');
assert(html.includes("r === 'management' || r === 'super_admin') return mgmtAvatar()"), 'userAvatarFallback must return mgmtAvatar for management');
assert(html.includes("aspect-ratio:1/1 !important"), 'Circular aspect-ratio rule must be defined');
assert(html.includes(".sp-app .ph .av.xxl{width:104px !important;height:104px !important"), 'Circular xxl profile avatar dimensions must be enforced');
console.log('✓ Executive mgmtAvatar and perfect 1:1 circular CSS rules verified.');

// Authority Avatar definition
assert(html.includes("const authAvatar = () =>"), 'authAvatar function must be defined');
assert(/if\s*\(\s*r\s*===\s*'authority'\s*\)\s*return\s*authAvatar\(\);/.test(html), 'userAvatarFallback must return authAvatar for authority');
console.log('✓ Authority authAvatar function and fallback verified.');

// 2. Behavioral VM execution of portal components
console.log('Executing frontend JS functions in simulated VM sandbox...');

function createMockElement(id = 'mock') {
  return {
    id,
    value: '',
    textContent: '',
    innerHTML: '',
    style: {},
    classList: { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false },
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => true,
    closest: () => null,
    appendChild: () => {},
    append: () => {},
    querySelectorAll: () => [],
    querySelector: () => null,
    hasChildNodes: () => false,
    focus: () => {},
    scrollIntoView: () => {},
    setAttribute: () => {},
    removeAttribute: () => {}
  };
}

const mockStorage = {};
const sandbox = {
  window: {
    location: { hostname: 'localhost' },
    UB_CONFIG: {
      apiBase: 'http://127.0.0.1:8010/api/v1',
      googleClientId: 'test-client-id.apps.googleusercontent.com',
      supportEmail: 'vishnukumawat6674@gmail.com'
    },
    addEventListener: () => {},
    scrollTo: () => {},
    setInterval: () => {},
    clearInterval: () => {},
    setTimeout: () => {},
    clearTimeout: () => {},
    localStorage: {
      getItem: k => mockStorage[k] || null,
      setItem: (k, v) => { mockStorage[k] = String(v); },
      removeItem: k => { delete mockStorage[k]; }
    }
  },
  document: {
    activeElement: null,
    querySelector: () => createMockElement('el'),
    querySelectorAll: () => [],
    getElementById: () => createMockElement('el'),
    addEventListener: () => {},
    removeEventListener: () => {}
  },
  localStorage: {
    getItem: k => mockStorage[k] || null,
    setItem: (k, v) => { mockStorage[k] = String(v); },
    removeItem: k => { delete mockStorage[k]; }
  },
  console,
  setTimeout: () => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
  clearInterval: () => {},
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: async () => ({ ok: true, status: 200, json: async () => ({}) })
};

// Extract relevant script block from index.html
const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/i);
assert(scriptMatch, 'script tag must exist in index.html');
const fullScript = scriptMatch[1];

sandbox.window.document = sandbox.document;
sandbox.window.window = sandbox.window;
sandbox.window.self = sandbox.window;
sandbox.global = sandbox;

const ctx = vm.createContext(sandbox);
vm.runInContext(fullScript, ctx);

function evalInCtx(expr) {
  return vm.runInContext(expr, ctx);
}

// Check S object and config
const S = evalInCtx('S');
assert(S, 'Global state S must exist');

// Test portalHeader
const mgmtHeader = evalInCtx("portalHeader('management', 'x', 'ocean')");
assert(!mgmtHeader.includes('id="bl"'), 'Management header must NOT contain #bl bell button');
assert(!mgmtHeader.includes('data-a="sp-bell"'), 'Management header must NOT contain sp-bell action');
assert(!mgmtHeader.includes('data-v="help"'), 'Management user menu must NOT contain Help & Support');
console.log('✓ portalHeader test passed for management: No bell icon, no help item.');

const facultyHeader = evalInCtx("portalHeader('faculty', 'tix', 'ocean')");
assert(facultyHeader.includes('id="bl"'), 'Faculty header MUST contain #bl bell button');
console.log('✓ portalHeader test passed for faculty: Bell icon remains intact.');

// Test userAvatar and fallback
const mgmtSvg = evalInCtx("userAvatar('management', 'sm')");
assert(mgmtSvg.includes('viewBox="0 0 64 64"'), 'Management avatar should be SVG viewBox 0 0 64 64');
assert(mgmtSvg.includes('fill="#234B32"'), 'Management avatar should have executive suit styling (deep forest)');
assert(!mgmtSvg.includes('M32 9L10 18l22 9 22-9z'), 'Management avatar must NOT contain graduation cap polygon');

const studentSvg = evalInCtx("userAvatar('student', 'sm')");
assert(studentSvg.includes('M32 9L10 18l22 9 22-9z'), 'Student avatar fallback still contains graduation cap');

const authoritySvg = evalInCtx("userAvatar('authority', 'sm')");
assert(authoritySvg.includes('viewBox="0 0 64 64"'), 'Authority avatar should be SVG viewBox 0 0 64 64');
assert(!authoritySvg.includes('M32 9L10 18l22 9 22-9z'), 'Authority avatar must NOT contain student graduation cap');
assert(authoritySvg.includes('fill="#d97706"'), 'Authority avatar has amber tie styling');
console.log('✓ userAvatar tests passed: Management (executive suit), Student (cap), Authority (admin suit, no cap).');

// Test Management Profile View
evalInCtx("S.role = 'management'; S.user = { full_name: 'Director Jane Doe', email: 'director@rishihood.edu.in', role: 'management' };");
const mgmtProfHtml = evalInCtx("managementProfile()");
assert(mgmtProfHtml.includes('Management Directorate') || mgmtProfHtml.includes('Executive Management'), 'Management profile should display executive role');
assert(mgmtProfHtml.includes('director@rishihood.edu.in'), 'Management profile should display email');
assert(mgmtProfHtml.includes('av xxl'), 'Management profile should display circular xxl avatar');
console.log('✓ managementProfile() renders executive profile correctly.');

// Test PART A: Management Statistics Redesign (5 Exact Sections)
evalInCtx(`
S.role = 'management';
S.analytics = {
  questions_total: 156,
  questions_by_day: [
    { day: '2026-11-18', count: 12 },
    { day: '2026-11-19', count: 18 },
    { day: '2026-11-20', count: 25 }
  ],
  tickets_by_day: [
    { day: '2026-11-18', count: 5 },
    { day: '2026-11-19', count: 7 },
    { day: '2026-11-20', count: 4 }
  ],
  ticket_totals: {
    total_tickets: 42,
    resolved_tickets: 38,
    resolution_rate: 0.9047,
    avg_first_response_hours: 2.4,
    campuses: [
      { name: 'Newton Campus', total_tickets: 24, resolved_tickets: 22, resolution_rate: 0.916, avg_first_response_hours: 1.8 },
      { name: 'Rishihood Campus', total_tickets: 18, resolved_tickets: 16, resolution_rate: 0.888, avg_first_response_hours: 3.1 }
    ]
  },
  gemini: {
    rows_recorded: 156,
    requests: 156,
    input_tokens: 38400,
    output_tokens: 12850,
    rows_with_input_tokens: 156,
    rows_with_output_tokens: 156,
    models: ['gemini-1.5-flash'],
    first_recorded_at: '2026-11-01T00:00:00Z'
  }
};
`);

const renderedStats = evalInCtx("mgmtPortalView('x')");
assert(renderedStats.includes('Management Stats'), 'mgmtPortalView(x) must render Management Stats heading');

// University Overview 5 cards must be completely removed per requirement
assert(!renderedStats.includes('University Overview'), 'University Overview section must be removed');
assert(!renderedStats.includes('Student Body'), 'Student Body card must be removed');
assert(!renderedStats.includes('Faculty Members'), 'Faculty Members card must be removed');
assert(!renderedStats.includes('Club Initiatives'), 'Club Initiatives card must be removed');
assert(!renderedStats.includes('Broadcast Notices'), 'Broadcast Notices card must be removed');

// Key figures: only the 7 main metrics (audit 4 Dec 2026). Campus and university totals were removed.
assert(renderedStats.includes('Key figures'), 'Key figures heading must exist');
for (const label of ['Questions asked', 'Tickets resolved', 'Resolution rate', 'Avg first response', 'Gemini performance', 'Input tokens', 'Output tokens']) {
  assert(renderedStats.includes(label), `Key figure ${label} must render`);
}
assert((renderedStats.match(/class="mg-kpi (warn)?"/g) || []).length === 7, 'Exactly 7 key figures before the operations data loads');
assert(renderedStats.includes('38,400') && renderedStats.includes('12,850'), 'Recorded token totals must be shown (answer calls before operations metrics)');
assert(!renderedStats.includes('By Campus') && !renderedStats.includes('University Totals'), 'Campus and university totals are no longer shown');
// Trends fall back to the older daily counts until operations metrics exist.
assert(renderedStats.includes('Questions per day') && renderedStats.includes('Tickets resolved per day'), 'Trend charts must render');
// Operations section: honest state when not recorded, real figures when recorded. No personal data either way.
evalInCtx("S.mgmtOps={recorded:false,metrics:{},backend:{uptime_seconds:90,gemini_configured:true}}");
assert(evalInCtx("mgmtPortalView('x')").includes('Nothing before that was recorded'), 'Unrecorded operations must say so, not show zeros');
evalInCtx(`S.mgmtOps={recorded:true,backend:{uptime_seconds:7200,gemini_configured:true},metrics:{days:30,recording_since:'2026-12-05T00:00:00Z',
  questions:{total:10,answered:6,refused:2,ai_error:1,timeout:1,retrieval_attempts:10,retrieval_failed:2,retrieval_with_evidence:7,avg_latency_ms:1800},
  gemini:{answer:{calls:8,success:7,failure:1,input_tokens:900,output_tokens:120,avg_latency_ms:1200,errors:{'HTTP 503 UNAVAILABLE':1}},query_embedding:{calls:10,success:10,failure:0,input_tokens:null,output_tokens:null,errors:{}}},
  api:{requests:200,errors_4xx:5,errors_5xx:2,hours_with_traffic:10,hours_with_server_errors:1,by_portal:{student:{requests:150,avg_ms:210,errors_4xx:3,errors_5xx:2},faculty:{requests:50,avg_ms:190,errors_4xx:2,errors_5xx:0}}},
  daily:[{day:'2026-12-05',questions:10,answered:6,ai_errors:2,api_requests:200,api_5xx:2,tickets_resolved:1}]}}`);
const ops = evalInCtx("mgmtPortalView('x')");
assert(ops.includes('94.4%'), 'Gemini performance = successful ÷ all calls (17 of 18)');
assert(ops.includes('70%'), 'Search success = questions with evidence ÷ searched questions');
assert(ops.includes('1%'), 'API server error rate = 5xx ÷ requests');
assert(ops.includes('90%'), 'Availability = active hours without server errors');
assert(ops.includes('HTTP 503 UNAVAILABLE'), 'Gemini error codes are listed');
assert(ops.includes('Student') && ops.includes('API requests per day'), 'Per-portal usage and request trend render');
const figures = ops.slice(ops.indexOf('Key figures'));
for (const bad of ['@', 'email', 'full_name', 'question_text']) assert(!figures.includes(bad), `No personal data: ${bad}`);
console.log('✓ Management Stats: 7 key figures, operations indicators and trends verified successfully.');

// Test PART B: Authority Portal Profile & Help & Support
evalInCtx("S.role = 'authority'; S.user = { full_name: 'Registrar John Smith', email: 'authority@unibuddy.edu', role: 'authority', department: 'Academic Affairs' };");

const authProfHtml = evalInCtx("authorityProfile()");
assert(authProfHtml.includes('Authority'), 'Authority profile must display Authority role');
assert(authProfHtml.includes('Registrar John Smith'), 'Authority profile must display full name');
assert(authProfHtml.includes('authority@unibuddy.edu'), 'Authority profile must display email');
assert(authProfHtml.includes('av xxl'), 'Authority profile must render circular XXL avatar');
console.log('✓ authorityProfile() renders Authority profile with circular XXL avatar & credentials.');

const authHelpHtml = evalInCtx("authorityHelp()");
assert(authHelpHtml.includes('vishnukumawat6674@gmail.com'), 'Authority Help & Support must display target support email vishnukumawat6674@gmail.com');
assert(authHelpHtml.includes('mail.google.com/mail/?view=cm'), 'Authority Help & Support must link to Gmail compose interface');
assert(authHelpHtml.includes('UniBuddy%20Authority%20Portal%20Support%20Request'), 'Authority Help & Support Gmail link must prefill subject');
console.log('✓ authorityHelp() renders Help & Support with vishnukumawat6674@gmail.com and Gmail compose link.');

const renderedAuthProf = evalInCtx("authorityPortalView('profile')");
assert(renderedAuthProf.includes('Registrar John Smith'), 'authorityPortalView(profile) routes to authorityProfile');

const renderedAuthHelp = evalInCtx("authorityPortalView('help')");
assert(renderedAuthHelp.includes('vishnukumawat6674@gmail.com'), 'authorityPortalView(help) routes to authorityHelp');
console.log('✓ authorityPortalView() routing for profile and help verified.');

console.log('================================================================');
console.log('ALL MANAGEMENT & AUTHORITY PORTAL VERIFICATION CHECKS PASSED!');
console.log('================================================================');
process.exit(0);
