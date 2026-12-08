-- Lesson quality: the judge's verdict on one evidence episode. Null verdict means not judged.

alter table lesson_evidence
    add column verdict text check (verdict in ('shown', 'rejected')),
    add column everywhere boolean,
    add column why text,
    add column judged_at timestamptz,
    add column judge_model text;
