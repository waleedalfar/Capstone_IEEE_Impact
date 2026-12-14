-- Evidence pilot feedback (Module 3, docs/MODULE_OWNER_DECISIONS.md D-56).
-- 1. One submission can hold several files and links (growth.evidence_items). The old single-artifact columns on
--    growth.evidence stay, filled with the first file and first link, so older readers keep working.
-- 2. Unfinished evidence is saved as a draft on the server (growth.evidence_drafts), one per move or, for past work,
--    one per wish. Draft files are uploaded as soon as they are chosen and keep their storage path when submitted.

create table growth.evidence_items (
  id uuid primary key default gen_random_uuid(),
  evidence_id uuid not null references growth.evidence (id) on delete cascade,
  kind text not null check (kind in ('file', 'link')),
  position int not null default 0,
  url text check (url is null or char_length(url) <= 2000),
  storage_path text,
  file_name text,
  file_mime text,
  file_size int,
  extracted_text text,
  created_at timestamptz not null default now(),
  check ((kind = 'link') = (url is not null)),
  check ((kind = 'file') = (storage_path is not null))
);
create index evidence_items_evidence_idx on growth.evidence_items (evidence_id, position);

-- Existing evidence: its one file or link becomes its first item.
insert into growth.evidence_items (evidence_id, kind, position, storage_path, file_name, file_mime)
  select id, 'file', 0, storage_path, file_name, file_mime from growth.evidence where storage_path is not null;
insert into growth.evidence_items (evidence_id, kind, position, url)
  select id, 'link', 1, artifact_url from growth.evidence where artifact_url is not null;

create table growth.evidence_drafts (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  selected_move_id uuid references wish.selected_moves (id) on delete cascade,
  wish_id uuid references wish.wishes (id) on delete cascade,
  summary text not null default '' check (char_length(summary) <= 4000),
  links jsonb not null default '[]'::jsonb,
  files jsonb not null default '[]'::jsonb,   -- [{id, name, mime, size, path, text}]
  updated_at timestamptz not null default now(),
  check (selected_move_id is not null or wish_id is not null)
);
create unique index evidence_drafts_move on growth.evidence_drafts (user_id, selected_move_id) where selected_move_id is not null;
create unique index evidence_drafts_past_work on growth.evidence_drafts (user_id, wish_id) where selected_move_id is null;
create index evidence_drafts_updated_idx on growth.evidence_drafts (updated_at);

alter table growth.evidence_items enable row level security;
alter table growth.evidence_drafts enable row level security;
