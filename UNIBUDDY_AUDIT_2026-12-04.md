
## 3. Test results (local, nothing deployed)

| Check | Result |
|---|---|
| Backend suite (`uv run pytest`, `unibuddy_test`) | 575 passed, 9 skipped; passed on 4 consecutive runs. One earlier run had a single failure that did not reproduce; not yet explained. |
| New backend tests | `test_request_limits.py` (413 for JSON, uploads own cap, per-session and per-address limits, health exempt, CORS on refusals); `test_assistant_fallback_and_metrics.py` (9); operations endpoint tests in `test_management_analytics.py` (role gate, bounded `days`, no personal data, "not recorded" instead of zero) |
| Front-end checks (`tests/*.check.js`) | All pass except `faculty-publish-notifications.check.js`, which also fails on `main` (it reads a `UB_COURSES` global that the page no longer defines). Management checks were updated to the new layout. New: `assistant-choice-and-announcements.check.js`. |
| Browser, local (`unibuddy_dev`, demo accounts) | Student: refused answer shows both choices; "Do not generate" remembered; "Generate a faculty query" creates one ticket, marks the answer "Sent to faculty", clears the form. Announcement "Read more" opens the popup; Esc, overlay click and scrolling of long text work. Faculty and Authority: take/reply/resolve update in place (183 → 153 elements kept, one new reply; no duplicate tickets). Management: 7 key figures, operations panel, trend charts render. |

Not verified: real RAG answers (no valid Gemini key locally), and the speed numbers after the page changes (section 4 measures the backend only).

## 4. Performance (backend, 200 ms round trip, main vs branch)

| Endpoint | main (ms) | branch (ms) |
|---|---|---|
| student documents | 822 | 420 |
| student announcements | 414 | 211 |
| student tickets | 413 | 210 |
| student dashboard | 2449 | 418 |
| conversations | 412 | 210 |
| faculty tickets | 416 | 213 |
| staff dashboard | 417 | 213 |
| faculty documents | 823 | 418 |
| courses | 412 | 209 |
| filter-options | 413 | 210 |
| authority announcements | 821 | 415 |
| management overview | 416 | 215 |
| management analytics | 823 | 212 |

Documents and announcements were measured before the parallel course-name change. Front end: course and option lists are now loaded once per session, and the page patches changed parts instead of rebuilding them. Loading skeletons appear on the Management stats page only; other screens were not timed in the browser.

## 5. Still needed before production (requires approval)

1. Apply `20261122120000` and `20261205100000` to Neon production, after a backup.
2. Check or replace `GEMINI_API_KEY` on Render (current key returns HTTP 400 for every embedding call).
3. Optional: put Render and Neon in one region (largest speed gain).
4. Set `RATE_LIMIT_GENERAL_PER_MINUTE`, `RATE_LIMIT_ANONYMOUS_PER_MINUTE` and `MAX_JSON_BODY_BYTES` on Render only if the defaults need changing. The defaults are in `config.py`.
5. Merge the branch, then manual deploy of backend and frontend, then live verification.
