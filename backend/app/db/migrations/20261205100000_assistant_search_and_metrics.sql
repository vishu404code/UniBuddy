-- Assistant search when embeddings fail, announcement search, and operational metrics. ADDITIVE.
--
-- Requires 20261122120000_ai_usage_operations (ai_usage_events accepts summary and embedding operations).
--
-- 1. search_document_chunks_text: exact-word (full-text) search over the chunks a student may read. Used when the
--    question cannot be embedded (Gemini embedding error), so documents can still answer instead of the reply
--    "could not check the documents". SECURITY INVOKER: the same row rules as the other chunk searches apply.
-- 2. search_announcements: exact-word search over the announcements the caller may read (announcement row rules,
--    including audience, campus and student targeting). SECURITY INVOKER.
-- 3. assistant_question_events: one row per student question with its outcome, duration and evidence counts.
--    It holds no question, no answer, no user id and no conversation id.
-- 4. ai_usage_events gains outcome, latency_ms and error_code, so failed Gemini calls are counted. Token counts
--    stay NULL for failures, so tokens are only ever counted from successful calls.
-- 5. api_request_stats: request counts per hour, per portal (role) and route group: requests, 4xx, 5xx, time.
--    No path parameters, no user ids.
-- 6. management_operations_metrics(days): aggregates of the above for Management. SECURITY DEFINER, counts only.

-- 1 ----------------------------------------------------------------------------------------------------------
create or replace function public.search_document_chunks_text(query_text text, match_count int)
returns table (
  chunk_id uuid, document_id uuid, title text, page_number int, content text,
  similarity float, keyword_hit boolean, score float
)
language sql
stable
security invoker
set search_path = public
as $$
  with q as (
    select websearch_to_tsquery('english', left(coalesce(query_text, ''), 500)) as all_words,
           (select to_tsquery('english', string_agg(quote_literal(lexeme) || ':*', ' | '))
              from unnest(tsvector_to_array(to_tsvector('english', left(coalesce(query_text, ''), 500)))) as lexeme
           ) as any_word
  )
  select dc.id, d.id, d.title, dc.page_number, dc.content,
         0::float as similarity,
         numnode(q.all_words) > 0 and dc.content_tsv @@ q.all_words as keyword_hit,
         ts_rank_cd(dc.content_tsv, q.any_word)::float as score
    from public.document_chunks dc
    join public.documents d on d.id = dc.document_id
    cross join q
   where q.any_word is not null and dc.content_tsv @@ q.any_word
   order by ts_rank_cd(dc.content_tsv, q.any_word) desc
   limit least(greatest(match_count, 1), 20);
$$;

revoke execute on function public.search_document_chunks_text(text, int) from public, anon;
grant execute on function public.search_document_chunks_text(text, int) to authenticated;

-- 2 ----------------------------------------------------------------------------------------------------------
alter table public.announcements
  add column if not exists search_tsv tsvector
  generated always as (
    setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
    setweight(to_tsvector('english', coalesce(category, '')), 'B') ||
    setweight(to_tsvector('english', coalesce(body, '')), 'C')
  ) stored;

create index if not exists announcements_search_tsv_idx on public.announcements using gin (search_tsv);

create or replace function public.search_announcements(query_text text, match_count int)
returns table (
  announcement_id uuid, title text, body text, category text, created_at timestamptz,
  keyword_hit boolean, score float
)
language sql
stable
security invoker
set search_path = public
as $$
  with q as (
    select websearch_to_tsquery('english', left(coalesce(query_text, ''), 500)) as all_words,
           (select to_tsquery('english', string_agg(quote_literal(lexeme) || ':*', ' | '))
              from unnest(tsvector_to_array(to_tsvector('english', left(coalesce(query_text, ''), 500)))) as lexeme
           ) as any_word
  )
  select a.id, a.title, a.body, a.category, a.created_at,
         numnode(q.all_words) > 0 and a.search_tsv @@ q.all_words as keyword_hit,
         ts_rank_cd(a.search_tsv, q.any_word)::float as score
    from public.announcements a
    cross join q
   where q.any_word is not null and a.search_tsv @@ q.any_word
   order by ts_rank_cd(a.search_tsv, q.any_word) desc, a.created_at desc
   limit least(greatest(match_count, 1), 10);
$$;

revoke execute on function public.search_announcements(text, int) from public, anon;
grant execute on function public.search_announcements(text, int) to authenticated;

-- 3 ----------------------------------------------------------------------------------------------------------
create table if not exists public.assistant_question_events (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  outcome text not null check (outcome in ('answered', 'refused', 'no_documents', 'quick', 'ai_error', 'timeout')),
  search_mode text check (search_mode in ('hybrid', 'vector', 'keyword', 'none')),
  latency_ms integer check (latency_ms is null or latency_ms >= 0),
  evidence_count integer check (evidence_count is null or evidence_count >= 0),
  citation_count integer check (citation_count is null or citation_count >= 0),
  announcement_sources integer check (announcement_sources is null or announcement_sources >= 0),
  error_code text check (error_code is null or char_length(error_code) <= 80)
);
create index if not exists assistant_question_events_created_idx on public.assistant_question_events (created_at);
alter table public.assistant_question_events enable row level security;
revoke all on public.assistant_question_events from public, anon, authenticated;
grant select, insert on public.assistant_question_events to service_role;

-- 4 ----------------------------------------------------------------------------------------------------------
alter table public.ai_usage_events
  add column if not exists outcome text not null default 'success',
  add column if not exists latency_ms integer,
  add column if not exists error_code text;
alter table public.ai_usage_events drop constraint if exists ai_usage_events_outcome_check;
alter table public.ai_usage_events
  add constraint ai_usage_events_outcome_check check (outcome in ('success', 'failure'));
alter table public.ai_usage_events drop constraint if exists ai_usage_events_failure_has_no_tokens;
alter table public.ai_usage_events
  add constraint ai_usage_events_failure_has_no_tokens
  check (outcome = 'success' or (input_tokens is null and output_tokens is null));

-- 5 ----------------------------------------------------------------------------------------------------------
create table if not exists public.api_request_stats (
  hour timestamptz not null,
  portal text not null check (portal in ('student', 'faculty', 'authority', 'management', 'anonymous')),
  route_group text not null check (char_length(route_group) between 1 and 40),
  requests integer not null default 0 check (requests >= 0),
  errors_4xx integer not null default 0 check (errors_4xx >= 0),
  errors_5xx integer not null default 0 check (errors_5xx >= 0),
  total_ms bigint not null default 0 check (total_ms >= 0),
  max_ms integer not null default 0 check (max_ms >= 0),
  primary key (hour, portal, route_group)
);
alter table public.api_request_stats enable row level security;
revoke all on public.api_request_stats from public, anon, authenticated;
grant select, insert, update on public.api_request_stats to service_role;

-- Adds one flush of in-memory counters (a JSON array of rows) in a single call.
create or replace function public.record_api_request_stats(p_rows jsonb)
returns void
language sql
security definer
set search_path = public
as $$
  insert into public.api_request_stats as s (hour, portal, route_group, requests, errors_4xx, errors_5xx, total_ms, max_ms)
  select (r->>'hour')::timestamptz, r->>'portal', r->>'route_group',
         (r->>'requests')::int, (r->>'errors_4xx')::int, (r->>'errors_5xx')::int,
         (r->>'total_ms')::bigint, (r->>'max_ms')::int
    from jsonb_array_elements(coalesce(p_rows, '[]'::jsonb)) r
  on conflict (hour, portal, route_group) do update set
    requests = s.requests + excluded.requests,
    errors_4xx = s.errors_4xx + excluded.errors_4xx,
    errors_5xx = s.errors_5xx + excluded.errors_5xx,
    total_ms = s.total_ms + excluded.total_ms,
    max_ms = greatest(s.max_ms, excluded.max_ms);
$$;
revoke execute on function public.record_api_request_stats(jsonb) from public, anon, authenticated;
grant execute on function public.record_api_request_stats(jsonb) to service_role;

-- 6 ----------------------------------------------------------------------------------------------------------
create or replace function public.management_operations_metrics(p_days int default 30)
returns jsonb
language sql
stable
security definer
set search_path = public
as $$
  with b as (
    select greatest(1, least(coalesce(p_days, 30), 365)) as days,
           (now() at time zone 'UTC')::date as today
  ),
  since as (select (b.today - (b.days - 1))::timestamp at time zone 'UTC' as t, b.days, b.today from b),
  qe as (select e.* from public.assistant_question_events e, since s where e.created_at >= s.t),
  -- Questions that needed a search (greetings and "no documents" replies are not retrieval attempts).
  searched as (select * from qe where outcome in ('answered', 'refused', 'ai_error', 'timeout')),
  ai as (select u.* from public.ai_usage_events u, since s where u.created_at >= s.t),
  api as (select r.* from public.api_request_stats r, since s where r.hour >= s.t),
  days as (select generate_series(s.today - (s.days - 1), s.today, interval '1 day')::date as day from since s)
  select jsonb_build_object(
    'days', (select days from since),
    'recording_since', (select min(created_at) from public.assistant_question_events),
    'questions', jsonb_build_object(
      'total', (select count(*) from qe),
      'answered', (select count(*) from qe where outcome = 'answered'),
      'refused', (select count(*) from qe where outcome = 'refused'),
      'no_documents', (select count(*) from qe where outcome = 'no_documents'),
      'quick', (select count(*) from qe where outcome = 'quick'),
      'ai_error', (select count(*) from qe where outcome = 'ai_error'),
      'timeout', (select count(*) from qe where outcome = 'timeout'),
      'keyword_fallback', (select count(*) from qe where search_mode = 'keyword'),
      'with_announcements', (select count(*) from qe where coalesce(announcement_sources, 0) > 0),
      'avg_latency_ms', (select round(avg(latency_ms)) from searched where latency_ms is not null),
      'p95_latency_ms', (select round(percentile_cont(0.95) within group (order by latency_ms)) from searched where latency_ms is not null),
      'retrieval_attempts', (select count(*) from searched),
      'retrieval_failed', (select count(*) from searched where outcome in ('ai_error', 'timeout')),
      'retrieval_with_evidence', (select count(*) from searched where coalesce(evidence_count, 0) > 0)
    ),
    'gemini', (select coalesce(jsonb_object_agg(operation, x), '{}'::jsonb) from (
      select operation, jsonb_build_object(
        'calls', sum(request_count),
        'success', sum(request_count) filter (where outcome = 'success'),
        'failure', sum(request_count) filter (where outcome = 'failure'),
        'input_tokens', sum(input_tokens) filter (where outcome = 'success'),
        'output_tokens', sum(output_tokens) filter (where outcome = 'success'),
        'calls_with_tokens', count(*) filter (where outcome = 'success' and input_tokens is not null),
        'avg_latency_ms', round(avg(latency_ms) filter (where outcome = 'success')),
        'errors', (select coalesce(jsonb_object_agg(code, n), '{}'::jsonb) from (
                     select coalesce(error_code, 'unknown') as code, count(*) as n from ai a2
                      where a2.operation = ai.operation and a2.outcome = 'failure' group by 1) e)
      ) as x from ai group by operation) g),
    'api', jsonb_build_object(
      'requests', (select coalesce(sum(requests), 0) from api),
      'errors_4xx', (select coalesce(sum(errors_4xx), 0) from api),
      'errors_5xx', (select coalesce(sum(errors_5xx), 0) from api),
      'avg_ms', (select round(sum(total_ms)::numeric / nullif(sum(requests), 0)) from api),
      'hours_with_traffic', (select count(distinct hour) from api),
      'hours_with_server_errors', (select count(distinct hour) from api where errors_5xx > 0),
      'by_portal', (select coalesce(jsonb_object_agg(portal, x), '{}'::jsonb) from (
        select portal, jsonb_build_object('requests', sum(requests), 'errors_4xx', sum(errors_4xx),
               'errors_5xx', sum(errors_5xx), 'avg_ms', round(sum(total_ms)::numeric / nullif(sum(requests), 0)),
               'max_ms', max(max_ms)) as x
          from api group by portal) p),
      'slowest_routes', (select coalesce(jsonb_agg(x order by avg_ms desc), '[]'::jsonb) from (
        select jsonb_build_object('route', route_group, 'requests', sum(requests),
               'avg_ms', round(sum(total_ms)::numeric / nullif(sum(requests), 0))) as x,
               sum(total_ms)::numeric / nullif(sum(requests), 0) as avg_ms
          from api group by route_group having sum(requests) >= 5 order by 2 desc limit 5) s)
    ),
    'daily', (select coalesce(jsonb_agg(jsonb_build_object(
        'day', d.day,
        'questions', (select count(*) from qe where (qe.created_at at time zone 'UTC')::date = d.day),
        'answered', (select count(*) from qe where outcome = 'answered' and (qe.created_at at time zone 'UTC')::date = d.day),
        'ai_errors', (select count(*) from qe where outcome in ('ai_error', 'timeout') and (qe.created_at at time zone 'UTC')::date = d.day),
        'api_requests', (select coalesce(sum(requests), 0) from api where (api.hour at time zone 'UTC')::date = d.day),
        'api_5xx', (select coalesce(sum(errors_5xx), 0) from api where (api.hour at time zone 'UTC')::date = d.day),
        'tickets_resolved', (select count(*) from public.tickets t where t.status = 'resolved' and (t.resolved_at at time zone 'UTC')::date = d.day),
        'avg_first_response_h', (select round((avg(extract(epoch from (t.first_response_at - t.created_at))) / 3600)::numeric, 2)
                                   from public.tickets t where (t.first_response_at at time zone 'UTC')::date = d.day)
      ) order by d.day), '[]'::jsonb) from days d)
  );
$$;

revoke execute on function public.management_operations_metrics(int) from public, anon, authenticated;
grant execute on function public.management_operations_metrics(int) to service_role;
