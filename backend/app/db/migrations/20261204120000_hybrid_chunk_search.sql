-- Hybrid document search for the assistant: meaning (vector) and exact words (full text), fused. ADDITIVE.
--
-- Why: vector search alone misses questions that hinge on exact words such as a course code ("CS-301"),
-- a form name or a date, when the passage's overall meaning is not close enough. Full-text search finds
-- those passages; vector search still finds passages that use different words. The two rankings are
-- combined with reciprocal rank fusion, so a passage found by both comes first.
--
-- Access is unchanged: the function is SECURITY INVOKER, so the row rules on document_chunks (and through
-- them can_read_document, campus, audience and student targeting) apply exactly as in match_document_chunks.
-- match_document_chunks stays for the backend version that still calls it.

alter table public.document_chunks
  add column if not exists content_tsv tsvector
  generated always as (to_tsvector('english', coalesce(content, ''))) stored;

create index if not exists document_chunks_content_tsv_idx on public.document_chunks using gin (content_tsv);

create or replace function public.search_document_chunks(
  query_embedding vector(1536),
  query_text text,
  match_count int,
  min_similarity float
)
returns table (
  chunk_id uuid,
  document_id uuid,
  title text,
  page_number int,
  content text,
  similarity float,
  keyword_hit boolean,
  score float
)
language sql
stable
security invoker
set search_path = public
as $$
  -- all_words: every searched word must appear (lets a passage slightly below the meaning bar count).
  -- any_word:  used only to rank, so passages sharing more of the words rise.
  with q as (
    select websearch_to_tsquery('english', left(coalesce(query_text, ''), 500)) as all_words,
           (select to_tsquery('english', string_agg(quote_literal(lexeme) || ':*', ' | '))
              from unnest(tsvector_to_array(to_tsvector('english', left(coalesce(query_text, ''), 500)))) as lexeme
           ) as any_word
  ),
  by_meaning as (
    select dc.id, row_number() over (order by dc.embedding <=> query_embedding) as rnk
      from public.document_chunks dc
     where dc.embedding is not null
     order by dc.embedding <=> query_embedding
     limit 40
  ),
  by_words as (
    select dc.id,
           row_number() over (order by ts_rank_cd(dc.content_tsv, q.any_word) desc) as rnk,
           numnode(q.all_words) > 0 and dc.content_tsv @@ q.all_words as all_hit
      from public.document_chunks dc, q
     where q.any_word is not null and dc.content_tsv @@ q.any_word
     order by ts_rank_cd(dc.content_tsv, q.any_word) desc
     limit 40
  ),
  fused as (
    select coalesce(m.id, w.id) as id,
           coalesce(1.0 / (60 + m.rnk), 0) + coalesce(1.0 / (60 + w.rnk), 0) as score,
           coalesce(w.all_hit, false) as keyword_hit
      from by_meaning m
      full join by_words w on w.id = m.id
  )
  select dc.id, d.id, d.title, dc.page_number, dc.content,
         1 - (dc.embedding <=> query_embedding) as similarity,
         f.keyword_hit,
         f.score
    from fused f
    join public.document_chunks dc on dc.id = f.id
    join public.documents d on d.id = dc.document_id
   where dc.embedding is not null
     -- A passage must be close in meaning, or contain every searched word and be only a little below the bar.
     and (1 - (dc.embedding <=> query_embedding) >= min_similarity
          or (f.keyword_hit and 1 - (dc.embedding <=> query_embedding) >= min_similarity - 0.1))
   order by f.score desc
   limit least(greatest(match_count, 1), 20);
$$;

revoke execute on function public.search_document_chunks(vector, text, int, float) from public, anon;
grant execute on function public.search_document_chunks(vector, text, int, float) to authenticated;
