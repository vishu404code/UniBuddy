-- Management overview as aggregates only, in one database call. ADDITIVE.
--
-- Before: the overview downloaded every profile, document, announcement and ticket row to the backend on
-- every page load (slow, and growing with the institution) and returned up to 50 student and faculty names
-- and emails plus ticket subjects to the browser. Management must see institutional statistics only.
-- Now: counts and distributions computed in the database. No names, emails, ticket text or chat text.
-- Document and announcement titles are institutional publications, not personal data, and stay listed.

create or replace function public.management_overview()
returns jsonb
language sql
stable
security definer
set search_path = public
as $$
  with
  p as (select role, department_id, course_id, batch_year, section from public.profiles),
  st as (select * from p where role = 'student'),
  fa as (select * from p where role = 'faculty'),
  t as (select status, first_response_at, created_at, resolved_at from public.tickets),
  d as (select id, title, scope, publication_status, batch_year, section, course_id, created_at from public.documents),
  a as (select id, title, category, audience, scope, is_important, batch_year, section, course_id, created_at
          from public.announcements)
  select jsonb_build_object(
    'students', jsonb_build_object(
      'total', (select count(*) from st),
      'breakdown', jsonb_build_object(
        'batch_year', coalesce((select jsonb_object_agg(k, n) from (select coalesce(batch_year::text, 'Not set') k, count(*) n from st group by 1) x), '{}'::jsonb),
        'course', coalesce((select jsonb_object_agg(k, n) from (select coalesce(c.name, 'Not set') k, count(*) n from st left join public.courses c on c.id = st.course_id group by 1) x), '{}'::jsonb),
        'section', coalesce((select jsonb_object_agg(k, n) from (select coalesce(section, 'Not set') k, count(*) n from st group by 1) x), '{}'::jsonb))),
    'faculty', jsonb_build_object(
      'total', (select count(*) from fa),
      'by_department', coalesce((select jsonb_object_agg(k, n) from (select coalesce(dp.name, 'Not set') k, count(*) n from fa left join public.departments dp on dp.id = fa.department_id group by 1) x), '{}'::jsonb)),
    'documents', jsonb_build_object(
      'total', (select count(*) from d),
      'by_status', coalesce((select jsonb_object_agg(k, n) from (select coalesce(publication_status, 'draft') k, count(*) n from d group by 1) x), '{}'::jsonb),
      'recent', coalesce((select jsonb_agg(r order by r.created_at desc) from (
          select d.id, coalesce(d.title, 'Untitled Document') title, coalesce(d.publication_status, 'draft') publication_status,
                 coalesce(d.scope, 'campus') scope, d.batch_year, d.section, c.name course, d.created_at
            from d left join public.courses c on c.id = d.course_id order by d.created_at desc limit 20) r), '[]'::jsonb)),
    'announcements', jsonb_build_object(
      'total', (select count(*) from a),
      'by_category', coalesce((select jsonb_object_agg(k, n) from (select coalesce(category, 'General') k, count(*) n from a group by 1) x), '{}'::jsonb),
      'by_target', jsonb_build_object(
        'All Students', (select count(*) from a where audience <> 'staff_only' and batch_year is null and section is null and course_id is null),
        'Targeted Academic', (select count(*) from a where audience <> 'staff_only' and (batch_year is not null or section is not null or course_id is not null)),
        'Staff Only', (select count(*) from a where audience = 'staff_only')),
      'recent', coalesce((select jsonb_agg(r order by r.created_at desc) from (
          select id, coalesce(title, 'Notice') title, coalesce(category, 'General') category, audience, scope, is_important, created_at
            from a order by created_at desc limit 10) r), '[]'::jsonb)),
    'tickets', jsonb_build_object(
      'total', (select count(*) from t),
      'by_status', jsonb_build_object(
        'submitted', (select count(*) from t where status = 'submitted'),
        'assigned', (select count(*) from t where status = 'assigned'),
        'in_progress', (select count(*) from t where status = 'in_progress'),
        'resolved', (select count(*) from t where status = 'resolved')),
      'responded', (select count(*) from t where first_response_at is not null),
      'awaiting_response', (select count(*) from t where first_response_at is null and status <> 'resolved'),
      'resolution_rate', (select case when count(*) = 0 then null else round(count(*) filter (where status = 'resolved')::numeric / count(*), 4) end from t),
      'avg_first_response_hours', (select round((avg(extract(epoch from first_response_at - created_at)) / 3600)::numeric, 2) from t where first_response_at is not null),
      'median_first_response_hours', (select round((percentile_cont(0.5) within group (order by extract(epoch from first_response_at - created_at)) / 3600)::numeric, 2) from t where first_response_at is not null),
      'avg_resolution_hours', (select round((avg(extract(epoch from resolved_at - created_at)) / 3600)::numeric, 2) from t where resolved_at is not null)),
    'platform', jsonb_build_object(
      'total_users', (select count(*) from p),
      'by_role', coalesce((select jsonb_object_agg(k, n) from (select coalesce(role, 'unknown') k, count(*) n from p group by 1) x), '{}'::jsonb)),
    'generated_at', now())
$$;

revoke execute on function public.management_overview() from public, anon, authenticated;
grant execute on function public.management_overview() to service_role;
