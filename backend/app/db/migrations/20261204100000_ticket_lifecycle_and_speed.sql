-- Ticket lifecycle, one-round-trip ticket writes, duplicate protection and reusable answers. ADDITIVE.
--
-- Why:
--   * A ticket could be closed while the reply typed in the same box was thrown away, so students saw
--     "Resolved" with no faculty response. A ticket now records when faculty first responded, and the
--     database refuses to resolve a ticket that has no response.
--   * Two faculty taking an unassigned ticket that was not in "submitted" could both succeed. Taking is
--     now checked against the current assignee under a row lock.
--   * Creating and updating a ticket took 4 to 7 sequential database round trips (about 0.5 s each from
--     the hosted backend). Each is now one function call.
--   * A double click or a retried request created two tickets. A request id makes the insert idempotent.
--   * Faculty can mark an answer as shareable, so students asking the same question see it first.
--
-- Nothing is removed. The old apply_ticket_update stays for the backend version that still calls it.

create extension if not exists pg_trgm;

alter table public.tickets
  add column if not exists first_response_at timestamptz,
  add column if not exists resolved_at timestamptz,
  add column if not exists share_answer boolean not null default false,
  add column if not exists client_request_id uuid;

-- Backfill from the timeline so old tickets get the same values new ones will.
update public.tickets t
   set first_response_at = r.first_reply
  from (select ticket_id, min(created_at) as first_reply
          from public.ticket_events where event_type = 'reply' group by ticket_id) r
 where r.ticket_id = t.id and t.first_response_at is null;

update public.tickets t
   set resolved_at = coalesce(
         (select max(e.created_at) from public.ticket_events e
           where e.ticket_id = t.id and e.event_type = 'status_change' and e.note ilike '%resolved%'),
         t.updated_at)
 where t.status = 'resolved' and t.resolved_at is null;

create unique index if not exists tickets_student_request_uidx
  on public.tickets (student_id, client_request_id) where client_request_id is not null;
create index if not exists tickets_campus_status_created_idx on public.tickets (campus_id, status, created_at desc);
create index if not exists tickets_student_created_idx on public.tickets (student_id, created_at desc);
create index if not exists tickets_assigned_idx on public.tickets (assigned_faculty_id) where assigned_faculty_id is not null;
create index if not exists ticket_events_ticket_created_idx on public.ticket_events (ticket_id, created_at);
create index if not exists tickets_shared_answer_trgm_idx
  on public.tickets using gin ((subject || ' ' || question) gin_trgm_ops) where share_answer and status = 'resolved';

-- The submission event was always rejected (the check did not list it) and the error was hidden.
alter table public.ticket_events drop constraint if exists ticket_events_event_type_check;
alter table public.ticket_events add constraint ticket_events_event_type_check
  check (event_type in ('submission', 'status_change', 'reply', 'assignment'));

-- Ticket row plus timeline, as the API returns it.
create or replace function public.ticket_with_events(p_ticket_id uuid)
returns jsonb
language sql
stable
security definer
set search_path = public
as $$
  select jsonb_build_object(
    'ticket', to_jsonb(t),
    'events', coalesce((
      select jsonb_agg(jsonb_build_object('id', e.id, 'event_type', e.event_type, 'note', e.note,
                                          'actor_id', e.actor_id, 'created_at', e.created_at)
                       -- Events written in one transaction share a timestamp; keep them in the order they happen.
                       order by e.created_at,
                                case e.event_type when 'submission' then 0 when 'assignment' then 1
                                                  when 'reply' then 2 else 3 end,
                                e.id)
        from public.ticket_events e where e.ticket_id = t.id), '[]'::jsonb))
  from public.tickets t where t.id = p_ticket_id
$$;

-- Creates a student's ticket, its submission event and the notifications in one transaction.
-- The same (student, request id) returns the ticket created the first time instead of a second one.
create or replace function public.create_ticket_once(
  p_student_id uuid,
  p_campus_id uuid,
  p_department_id uuid,
  p_subject text,
  p_question text,
  p_description text,
  p_priority text,
  p_client_request_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_id uuid;
  v_number text;
begin
  if p_client_request_id is not null then
    select id into v_id from public.tickets
     where student_id = p_student_id and client_request_id = p_client_request_id;
    if found then
      return public.ticket_with_events(v_id) || jsonb_build_object('duplicate', true);
    end if;
  end if;

  if p_department_id is not null and not exists (
       select 1 from public.departments where id = p_department_id and campus_id = p_campus_id) then
    raise exception 'department_not_in_campus';
  end if;

  insert into public.tickets (student_id, campus_id, department_id, subject, question, description, priority,
                              status, client_request_id)
  values (p_student_id, p_campus_id, p_department_id, left(btrim(p_subject), 120), btrim(p_question),
          nullif(btrim(coalesce(p_description, '')), ''), coalesce(p_priority, 'medium'), 'submitted',
          p_client_request_id)
  on conflict (student_id, client_request_id) where client_request_id is not null do nothing
  returning id, ticket_number into v_id, v_number;

  if v_id is null then  -- the same request arrived twice at the same moment
    select id into v_id from public.tickets
     where student_id = p_student_id and client_request_id = p_client_request_id;
    return public.ticket_with_events(v_id) || jsonb_build_object('duplicate', true);
  end if;

  insert into public.ticket_events (ticket_id, actor_id, event_type, note)
  values (v_id, p_student_id, 'submission', 'Query submitted');

  insert into public.notifications (user_id, text, ticket_id)
  values (p_student_id, 'Your ticket ' || v_number || ' was created.', v_id);

  -- Faculty of the chosen department can open the ticket, so they are told about it. A ticket with no
  -- department is visible to the campus Authority only (faculty could not open it), so Authority is told.
  insert into public.notifications (user_id, text, ticket_id)
  select p.id, 'New student query ' || v_number || ': ' || left(btrim(p_subject), 60), v_id
    from public.profiles p
   where p.campus_id = p_campus_id
     and ((p_department_id is not null and p.role = 'faculty' and p.department_id = p_department_id)
          or (p_department_id is null and p.role = 'authority'));

  return public.ticket_with_events(v_id) || jsonb_build_object('duplicate', false);
end;
$$;

-- Applies one staff action under a row lock and returns the ticket with its timeline.
--   p_take:   assign to p_actor (only when unassigned or already theirs)
--   p_status: requested status (forward only; 'resolved' needs a response, given now or earlier)
--   p_reply:  faculty response text
-- Errors (raised as text the backend maps to clear messages): ticket_not_found, ticket_changed,
-- already_assigned, ticket_resolved, bad_transition, response_required.
create or replace function public.apply_ticket_change(
  p_ticket_id uuid,
  p_actor uuid,
  p_expected_status text,
  p_take boolean,
  p_status text,
  p_reply text,
  p_share_answer boolean
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  t public.tickets%rowtype;
  v_order constant jsonb := '{"submitted":0,"assigned":1,"in_progress":2,"resolved":3}';
  v_status text;
  v_reply text := nullif(btrim(coalesce(p_reply, '')), '');
  v_notify text;
begin
  select * into t from public.tickets where id = p_ticket_id for update;
  if not found then raise exception 'ticket_not_found'; end if;
  if t.status <> p_expected_status then raise exception 'ticket_changed'; end if;
  if t.status = 'resolved' then raise exception 'ticket_resolved'; end if;

  v_status := t.status;

  if coalesce(p_take, false) then
    if t.assigned_faculty_id is not null and t.assigned_faculty_id <> p_actor then
      raise exception 'already_assigned';
    end if;
    if t.assigned_faculty_id is null then
      update public.tickets set assigned_faculty_id = p_actor where id = t.id;
      insert into public.ticket_events (ticket_id, actor_id, event_type, note)
      values (t.id, p_actor, 'assignment', 'Ticket taken by faculty');
      if v_status = 'submitted' then
        v_status := 'assigned';
      end if;
      v_notify := 'Ticket ' || t.ticket_number || ' was accepted by faculty.';
    end if;
  end if;

  if v_reply is not null then
    insert into public.ticket_events (ticket_id, actor_id, event_type, note) values (t.id, p_actor, 'reply', v_reply);
    update public.tickets set first_response_at = coalesce(first_response_at, now()) where id = t.id;
    -- A response moves a ticket that nobody marked as in progress to In Progress.
    if v_status in ('submitted', 'assigned') and coalesce(p_status, '') <> 'resolved' then
      v_status := 'in_progress';
    end if;
    v_notify := 'Faculty responded to ticket ' || t.ticket_number || '.';
  end if;

  if p_status is not null then
    if (v_order ->> p_status)::int < (v_order ->> v_status)::int
       or (p_status = v_status and p_status <> 'in_progress') then
      raise exception 'bad_transition';
    end if;
    if p_status = 'resolved' then
      if v_reply is null and not exists (
           select 1 from public.ticket_events where ticket_id = t.id and event_type = 'reply') then
        raise exception 'response_required';
      end if;
      update public.tickets set resolved_at = now(), share_answer = coalesce(p_share_answer, false) where id = t.id;
      v_notify := 'Ticket ' || t.ticket_number || ' was resolved.';
    end if;
    v_status := p_status;
  end if;

  if v_status <> t.status then
    update public.tickets set status = v_status where id = t.id;
    insert into public.ticket_events (ticket_id, actor_id, event_type, note)
    values (t.id, p_actor, 'status_change',
            'Status changed to ' || case v_status when 'assigned' then 'Assigned' when 'in_progress' then 'In Progress'
                                                  when 'resolved' then 'Resolved' else 'Submitted' end);
  end if;

  if v_notify is not null then
    insert into public.notifications (user_id, text, ticket_id) values (t.student_id, v_notify, t.id);
  end if;

  return public.ticket_with_events(t.id);
end;
$$;

-- Shared answers to questions like this one, from resolved tickets on the same campus whose faculty chose
-- to share the answer. Only the subject and the faculty answer are returned: no student, no ticket owner.
create or replace function public.similar_shared_answers(p_campus_id uuid, p_text text, p_limit int default 3)
returns table (ticket_id uuid, subject text, answer text, answered_at timestamptz, score real)
language sql
stable
security definer
set search_path = public
as $$
  with q as (select left(btrim(coalesce(p_text, '')), 500) as txt)
  select t.id, t.subject, r.note, r.created_at,
         greatest(similarity(t.subject || ' ' || t.question, q.txt),
                  word_similarity(q.txt, t.subject || ' ' || t.question))::real as score
    from public.tickets t
    cross join q
    join lateral (select e.note, e.created_at from public.ticket_events e
                   where e.ticket_id = t.id and e.event_type = 'reply'
                   order by e.created_at desc limit 1) r on true
   where t.share_answer and t.status = 'resolved' and t.campus_id = p_campus_id
     and char_length(q.txt) >= 8
     and greatest(similarity(t.subject || ' ' || t.question, q.txt),
                  word_similarity(q.txt, t.subject || ' ' || t.question)) >= 0.35
   order by score desc, r.created_at desc
   limit least(greatest(coalesce(p_limit, 3), 1), 5)
$$;

revoke execute on function public.ticket_with_events(uuid) from public, anon, authenticated;
revoke execute on function public.create_ticket_once(uuid, uuid, uuid, text, text, text, text, uuid) from public, anon, authenticated;
revoke execute on function public.apply_ticket_change(uuid, uuid, text, boolean, text, text, boolean) from public, anon, authenticated;
revoke execute on function public.similar_shared_answers(uuid, text, int) from public, anon, authenticated;
grant execute on function public.ticket_with_events(uuid) to service_role;
grant execute on function public.create_ticket_once(uuid, uuid, uuid, text, text, text, text, uuid) to service_role;
grant execute on function public.apply_ticket_change(uuid, uuid, text, boolean, text, text, boolean) to service_role;
grant execute on function public.similar_shared_answers(uuid, text, int) to service_role;
