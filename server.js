const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = parseInt(process.env.PORT, 10) || 3000;
const ALT_PORT = process.env.ALT_PORT === undefined ? 8099 : parseInt(process.env.ALT_PORT, 10);
const BACKEND_URL = process.env.BACKEND_URL || 'http://127.0.0.1:8000';
// Local preview server: listen on this machine only unless HOST is set on purpose.
const HOST = process.env.HOST || '127.0.0.1';

// Only these files are public. Everything else in the folder (backend/.env, .git, source code,
// tests) is refused, so secrets in the working copy can never be downloaded through this server.
const PUBLIC_FILES = new Set([
  'index.html',
  'login.html',
  'logo.png',
  'runtime-config.js',
  'UniBuddy-Wireframes.pdf',
]);

const SECURITY_HEADERS = {
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'strict-origin-when-cross-origin',
};

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.pdf': 'application/pdf'
};

function handleRequest(req, res) {
  // Proxy /api/* to the FastAPI backend
  if (req.url.startsWith('/api/')) {
    const targetUrl = new URL(req.url, BACKEND_URL);
    const headers = { ...req.headers, host: targetUrl.host };
    const proxyReq = http.request(
      targetUrl,
      {
        method: req.method,
        headers,
      },
      (proxyRes) => {
        res.writeHead(proxyRes.statusCode, proxyRes.headers);
        proxyRes.pipe(res, { end: true });
      }
    );
    proxyReq.on('error', (err) => {
      res.writeHead(502, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ detail: { code: 'backend_unavailable', message: 'Backend service offline: ' + err.message } }));
    });
    req.pipe(proxyReq, { end: true });
    return;
  }

  let reqPath;
  try {
    reqPath = decodeURIComponent(req.url.split('?')[0]);
  } catch (e) {
    res.writeHead(400, { 'Content-Type': 'text/plain', ...SECURITY_HEADERS });
    res.end('400 Bad Request');
    return;
  }
  if (reqPath === '/' || reqPath === '') {
    reqPath = '/index.html';
  } else if (reqPath === '/login') {
    reqPath = '/login.html';
  }

  // Serve only a listed public file from the top of this folder. Any other path (a folder, a
  // dotfile, "..", backend/.env) gets the app page for client-side routing, never the file.
  const name = path.posix.normalize(reqPath).replace(/^\/+/, '');
  const fileName = PUBLIC_FILES.has(name) ? name : 'index.html';
  const filePath = path.join(__dirname, fileName);

  fs.readFile(filePath, (readErr, content) => {
    if (readErr) {
      res.writeHead(404, { 'Content-Type': 'text/plain', ...SECURITY_HEADERS });
      res.end('404 Not Found');
      return;
    }
    const ext = path.extname(filePath).toLowerCase();
    const contentType = MIME_TYPES[ext] || 'application/octet-stream';
    res.writeHead(200, { 'Content-Type': contentType, ...SECURITY_HEADERS });
    res.end(content);
  });
}

const server = http.createServer(handleRequest);
server.listen(PORT, HOST, () => {
  console.log(`UniBuddy server running at http://${HOST === '127.0.0.1' ? 'localhost' : HOST}:${PORT}/`);
});

if (ALT_PORT && ALT_PORT !== PORT) {
  const altServer = http.createServer(handleRequest);
  altServer.listen(ALT_PORT, '127.0.0.1', () => {
    console.log(`Google OAuth authorized origin preview also running at http://127.0.0.1:${ALT_PORT}/`);
  });
}
