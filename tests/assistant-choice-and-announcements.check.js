// Regression checks for the 4 Dec 2026 audit: the student's choice after a refused or failed answer (no ticket
// is ever created on its own), announcement citations and the student announcement popup.
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const vm = require('vm');

console.log('--- Assistant choice and announcement popup ---');

const htmlPath = path.join(__dirname, '..', 'index.html');
const html = fs.readFileSync(htmlPath, 'utf8');

// Set up VM mock environment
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
    location: { hostname: 'localhost', hash: '' },
    UB_CONFIG: {
      apiBase: 'http://127.0.0.1:8010/api/v1',
      googleClientId: 'test-client-id.apps.googleusercontent.com',
      supportEmail: 'support@example.test'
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

sandbox.window.document = sandbox.document;
sandbox.window.window = sandbox.window;
sandbox.window.self = sandbox.window;
sandbox.global = sandbox;

const scriptMatch = html.match(/<script>([\s\S]*?)<\/script>/i);
assert(scriptMatch, 'script tag must exist in index.html');
const fullScript = scriptMatch[1];

const ctx = vm.createContext(sandbox);
vm.runInContext(fullScript, ctx);

function evalInCtx(expr) {
  return vm.runInContext(expr, ctx);
}

evalInCtx(`
S.role = 'student'; S.view = 'chat'; S.user = { id: 'u1', full_name: 'Test Student' };
S.chat = [
  { r: 'u', t: 'What is the hostel withdrawal fee?' },
  { r: 'a', k: 'nf', t: 'I could not find a reliable answer.' },
  { r: 'u', t: 'When do exams start?' },
  { r: 'a', k: 'ok', t: 'On 12 December [1].', citations: [{ kind: 'announcement', announcement_id: 'ann-1', title: 'Exam schedule', page: null }] },
  { r: 'u', t: 'Library hours?' },
  { r: 'a', k: 'err', t: 'UniBuddy could not check the documents just now.' },
];
`);
let chat = evalInCtx('studentChat()');
// A refused answer and a failed answer each offer both choices, pointing at their own message.
assert(chat.includes('data-a="rq-dialog" data-v="1"') && chat.includes('data-a="rq-no" data-v="1"'), 'Refused answer offers both choices');
assert(chat.includes('data-a="rq-dialog" data-v="5"') && chat.includes('data-a="rq-no" data-v="5"'), 'Failed answer offers both choices');
assert((chat.match(/Generate a faculty query/g) || []).length === 2 && (chat.match(/Do not generate a query/g) || []).length === 2, 'Exactly the two failed answers get the choice');
assert(chat.includes('did not find a reliable answer') && chat.includes('could not check the documents and announcements just now'), 'Each choice explains why');
// A good answer keeps only the small optional link, never the choice card.
assert(chat.includes('data-a="rq-dialog" data-v="3"') && !chat.includes('data-a="rq-no" data-v="3"'), 'Answered question has only the optional link');
// Announcement citations open the announcement, not a PDF.
assert(chat.includes('data-a="sp-ann-cite" data-v="ann-1"') && chat.includes('Announcement: Exam schedule'), 'Announcement citation opens the popup');
assert(!chat.includes('data-a="view-pdf" data-v="ann-1"'), 'Announcement citation is never opened as a PDF');

// "Do not generate" records the choice and leaves a way back; a sent query is shown on the answer.
evalInCtx(`S.chat[1].rqNo = true; S.chat[5].fw = 'UB-0042';`);
chat = evalInCtx('studentChat()');
assert(chat.includes('No query was sent') && !chat.includes('data-a="rq-no" data-v="1"'), 'Declined choice is remembered');
assert(chat.includes('Sent to faculty as UB-0042') && !chat.includes('data-a="rq-no" data-v="5"'), 'Sent query is shown');
assert(evalInCtx('(S.tickets || []).length') === 0, 'No ticket is ever created on its own');

// Student announcements: Read more opens the popup by id with the full text; no inline expand.
const longBody = 'Line of text. '.repeat(40);
evalInCtx(`S.view = 'ann'; S.announcements = [{ id: 'ann-1', t: 'Exam schedule', b: ${JSON.stringify(longBody)}, c: 'Exams', d: '4/12/2026', scope: 'campus', audience: 'all_students', by: 'Exams office' }];`);
const annPage = evalInCtx("studentView('ann')");
assert(annPage.includes('data-a="sp-ann-open" data-v="ann-1"') && !annPage.includes('sp-ann-ex'), 'Read more opens the popup');
assert(!annPage.includes(longBody), 'The list shows a short preview only');
evalInCtx(`S.modal = { type: 'ann-detail', id: 'ann-1' };`);
const popup = evalInCtx('modal()');
assert(popup.includes(longBody.trim()) && popup.includes('ann-body') && popup.includes('role="dialog"'), 'Popup shows the full text in a scrollable dialog');
assert(popup.includes('Exams') && popup.includes('4/12/2026') && popup.includes('data-a="mc"'), 'Popup shows category, date and a close button');
assert(typeof evalInCtx('closeModal') === 'function' && typeof evalInCtx('patchChildren') === 'function', 'Esc/overlay close and the in-place page patch exist');

// Student Portal always opens on a fresh New Chat and keeps previous conversations in Recent Chats.
(async () => {
  evalInCtx(`
    S.role = 'student';
    S.view = 'chat';
    S.user = { id: 'u-fresh', role: 'student', full_name: 'Fresh Student' };
    S.chat = [];
    S.hist = [];
    S.conversationId = null;
    S.restoredChat = false;
    S.chatOwner = 'u-fresh';
    localStorage.setItem('ub-token', 'fake-jwt');
    apiCall = async (path) => {
      if (path.startsWith('/chat/conversations?')) {
        return { ok: true, status: 200, data: { items: [{ id: 'conv-prev-1', title: 'Previous chat' }] } };
      }
      if (path === '/chat/conversations/conv-prev-1/messages?limit=100') {
        return { ok: true, status: 200, data: { items: [{ id: 'm1', role: 'user', content: 'Old question', created_at: new Date().toISOString() }] } };
      }
      return { ok: true, status: 200, data: { items: [] } };
    };
  `);
  await evalInCtx("loadViewData('chat')");
  assert.strictEqual(evalInCtx('S.hist.length'), 1, 'Recent Chats still loads previous conversations');
  assert.strictEqual(evalInCtx('S.conversationId'), null, 'Student Portal does not auto-select previous conversation');
  assert.strictEqual(evalInCtx('S.chat.length'), 0, 'Student Portal opens on a fresh New Chat');

  // Manual selection from Recent Chats opens the selected conversation without altering history.
  const opened = await evalInCtx("openConversation('conv-prev-1', false)");
  assert.strictEqual(opened, true, 'Student can manually open a previous conversation');
  assert.strictEqual(evalInCtx('S.conversationId'), 'conv-prev-1', 'Manual selection sets active conversationId');
  assert.strictEqual(evalInCtx('S.chat.length'), 1, 'Manual selection loads conversation messages');
  assert.strictEqual(evalInCtx('S.hist.length'), 1, 'Recent Chats list remains intact');

  // Switching to New Chat clears active messages without removing Recent Chats.
  evalInCtx('newChat()');
  assert.strictEqual(evalInCtx('S.conversationId'), null, 'newChat clears conversationId');
  assert.strictEqual(evalInCtx('S.chat.length'), 0, 'newChat clears active chat messages');
  assert.strictEqual(evalInCtx('S.hist.length'), 1, 'newChat preserves Recent Chats');

  console.log('✓ Assistant choice, announcement citations, student announcement popup, and fresh New Chat verified.');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
