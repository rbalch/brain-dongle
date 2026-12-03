-- M2: full-text index over a whole episode (ask, final answer, turns, tool calls, subagents).

alter table episodes add column search tsvector;
create index episodes_search_idx on episodes using gin (search);

-- The search fill reads a session's turns and a turn's tool calls once per episode.
create index if not exists turns_session_id_idx on turns (session_id);
create index if not exists tool_calls_turn_id_idx on tool_calls (turn_id);
