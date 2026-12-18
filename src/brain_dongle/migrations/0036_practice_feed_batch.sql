create table practice_feed_batch_tags (
    batch_id uuid not null,
    case_id text not null,
    revision integer not null,
    feed_session_id uuid not null,
    was_skipped boolean not null,
    primary key (case_id, revision),
    foreign key (case_id, revision) references practice_tags (case_id, revision)
);

create trigger practice_feed_batch_tags_append_only before update or delete on practice_feed_batch_tags
for each row execute function preserve_practice_tag();
