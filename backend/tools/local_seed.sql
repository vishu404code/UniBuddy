-- LOCAL DEVELOPMENT ONLY. Fictional demo data for a local database (never Neon/production).
-- Run as the local database owner after `tools/first_run.py schema`:
--   psql -h localhost -d unibuddy_dev -f backend/tools/local_seed.sql
begin;
insert into public.campuses (id, name, code) values
  ('c0000000-0000-4000-8000-000000000001', 'Rishihood University, Sonipat', 'sonipat')
on conflict do nothing;
insert into public.departments (id, campus_id, name) values
  ('d0000000-0000-4000-8000-000000000001', 'c0000000-0000-4000-8000-000000000001', 'Computer Science'),
  ('d0000000-0000-4000-8000-000000000002', 'c0000000-0000-4000-8000-000000000001', 'Administration'),
  ('d0000000-0000-4000-8000-000000000003', 'c0000000-0000-4000-8000-000000000001', 'Examinations')
on conflict do nothing;
insert into public.account_identities (id, email) values
  ('a0000000-0000-4000-8000-000000000001', 'authority@unibuddy.demo'),
  ('a0000000-0000-4000-8000-000000000002', 'faculty@unibuddy.demo'),
  ('a0000000-0000-4000-8000-000000000003', 'faculty2@unibuddy.demo'),
  ('a0000000-0000-4000-8000-000000000004', 'student@unibuddy.demo'),
  ('a0000000-0000-4000-8000-000000000005', 'student2@unibuddy.demo'),
  ('a0000000-0000-4000-8000-000000000006', 'management@unibuddy.demo')
on conflict do nothing;
insert into public.profiles (id, email, full_name, role, campus_id, department_id) values
  ('a0000000-0000-4000-8000-000000000001', 'authority@unibuddy.demo', 'Campus Authority', 'authority', 'c0000000-0000-4000-8000-000000000001', null),
  ('a0000000-0000-4000-8000-000000000002', 'faculty@unibuddy.demo', 'Dr. Mehta', 'faculty', 'c0000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000001'),
  ('a0000000-0000-4000-8000-000000000003', 'faculty2@unibuddy.demo', 'Prof. Rao', 'faculty', 'c0000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000003'),
  ('a0000000-0000-4000-8000-000000000004', 'student@unibuddy.demo', 'Aarav Sharma', 'student', 'c0000000-0000-4000-8000-000000000001', null),
  ('a0000000-0000-4000-8000-000000000005', 'student2@unibuddy.demo', 'Diya Verma', 'student', 'c0000000-0000-4000-8000-000000000001', null),
  ('a0000000-0000-4000-8000-000000000006', 'management@unibuddy.demo', 'Management Office', 'management', null, null)
on conflict do nothing;
insert into public.courses (id, campus_id, name, created_by) values
  ('e0000000-0000-4000-8000-000000000001', 'c0000000-0000-4000-8000-000000000001', 'B.Tech CS & AI', 'a0000000-0000-4000-8000-000000000001'),
  ('e0000000-0000-4000-8000-000000000002', 'c0000000-0000-4000-8000-000000000001', 'B.Tech CS & DS', 'a0000000-0000-4000-8000-000000000001')
on conflict do nothing;
insert into public.filter_options (campus_id, kind, value, created_by) values
  ('c0000000-0000-4000-8000-000000000001', 'batch', '2025', 'a0000000-0000-4000-8000-000000000001'),
  ('c0000000-0000-4000-8000-000000000001', 'section', 'A', 'a0000000-0000-4000-8000-000000000001'),
  ('c0000000-0000-4000-8000-000000000001', 'section', 'B', 'a0000000-0000-4000-8000-000000000001')
on conflict do nothing;
update public.profiles set batch_year = 2025, section = 'A', course_id = 'e0000000-0000-4000-8000-000000000001'
 where id = 'a0000000-0000-4000-8000-000000000004';
update public.profiles set batch_year = 2025, section = 'B', course_id = 'e0000000-0000-4000-8000-000000000002'
 where id = 'a0000000-0000-4000-8000-000000000005';

-- Tickets in every state, with timestamps spread over the last days.
insert into public.tickets (id, student_id, campus_id, department_id, assigned_faculty_id, subject, question, priority, status, created_at) values
  ('70000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000004', 'c0000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000001', null,
   'Lab record submission date', 'When is the last date to submit the DBMS lab record?', 'medium', 'submitted', now() - interval '2 hours'),
  ('70000000-0000-4000-8000-000000000002', 'a0000000-0000-4000-8000-000000000004', 'c0000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000002',
   'Attendance shortage', 'My attendance shows 68%. Can medical leave be counted?', 'high', 'in_progress', now() - interval '1 day'),
  ('70000000-0000-4000-8000-000000000003', 'a0000000-0000-4000-8000-000000000005', 'c0000000-0000-4000-8000-000000000001', 'd0000000-0000-4000-8000-000000000003', 'a0000000-0000-4000-8000-000000000003',
   'Re-evaluation fee', 'What is the fee for re-evaluation of the mid-term paper?', 'low', 'resolved', now() - interval '3 days'),
  ('70000000-0000-4000-8000-000000000004', 'a0000000-0000-4000-8000-000000000005', 'c0000000-0000-4000-8000-000000000001', null, null,
   'Hostel Wi-Fi', 'Wi-Fi in block C has been down since Monday.', 'medium', 'submitted', now() - interval '5 hours')
on conflict do nothing;
insert into public.ticket_events (ticket_id, actor_id, event_type, note, created_at) values
  ('70000000-0000-4000-8000-000000000002', 'a0000000-0000-4000-8000-000000000002', 'assignment', 'Ticket taken by faculty', now() - interval '20 hours'),
  ('70000000-0000-4000-8000-000000000002', 'a0000000-0000-4000-8000-000000000002', 'status_change', 'Status changed to In Progress', now() - interval '20 hours'),
  ('70000000-0000-4000-8000-000000000003', 'a0000000-0000-4000-8000-000000000003', 'assignment', 'Ticket taken by faculty', now() - interval '70 hours'),
  ('70000000-0000-4000-8000-000000000003', 'a0000000-0000-4000-8000-000000000003', 'reply', 'The re-evaluation fee is Rs 500 per paper. Apply on the exam portal within 7 days of results.', now() - interval '68 hours'),
  ('70000000-0000-4000-8000-000000000003', 'a0000000-0000-4000-8000-000000000003', 'status_change', 'Status changed to Resolved', now() - interval '67 hours');

insert into public.announcements (audience, scope, campus_id, category, title, body, is_important, published_by) values
  ('all_students', 'campus', 'c0000000-0000-4000-8000-000000000001', 'Academic', 'Mid-semester exams', 'Mid-semester exams start on 15 December. The timetable is on the notice board.', true, 'a0000000-0000-4000-8000-000000000001'),
  ('all_students', 'campus', 'c0000000-0000-4000-8000-000000000001', 'General', 'Library hours extended', 'The library stays open until 11 pm during exam weeks.', false, 'a0000000-0000-4000-8000-000000000002');
commit;
