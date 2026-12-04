-- M3 (prompt r2): gold labels answer two questions. is_correction now means "a durable lesson"; pushback means the
-- lesson came from the human pushing back. Existing labels were all pushback corrections.

alter table gold_labels add column pushback boolean not null default false;
update gold_labels set pushback = is_correction;
alter table gold_labels add check (not pushback or is_correction);

alter table reflector_scores
    add column pushback_tp int not null default 0,
    add column pushback_fp int not null default 0,
    add column pushback_fn int not null default 0;
