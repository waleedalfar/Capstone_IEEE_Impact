-- Wish Engine guided chat (Module 2, docs/MODULE_OWNER_DECISIONS.md D-57). Free-text questions a student asks the chat,
-- and its replies, kept per wish (wish_id null before the wish is saved). Out-of-scope questions are stored with
-- in_scope = false and the fixed reply, so the team can see what students try to ask.

create table wish.chat_messages (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  wish_id uuid references wish.wishes (id) on delete cascade,
  role text not null check (role in ('student', 'guide')),
  stage text not null check (stage in ('wish', 'why', 'questions', 'moves', 'evidence')),
  body text not null check (char_length(body) between 1 and 1000),
  in_scope boolean,
  action text check (action is null or action in ('none', 'explain_move', 'new_options', 'edit_answer', 'evidence_check')),
  provider text,
  model text,
  prompt_version text,
  created_at timestamptz not null default now()
);
create index chat_messages_user_wish_idx on wish.chat_messages (user_id, wish_id, created_at);

alter table wish.chat_messages enable row level security;
