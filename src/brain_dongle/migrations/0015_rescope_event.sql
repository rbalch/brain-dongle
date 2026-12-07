-- A repair run rescopes stored lessons; the event is maintenance, not learning.
alter table lesson_events drop constraint lesson_events_action_check;
alter table lesson_events
    add constraint lesson_events_action_check
    check (action in ('new', 'reinforce', 'narrow', 'replace', 'promote', 'edit', 'kill', 'rescope'));
