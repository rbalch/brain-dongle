-- A held promotion is visible to the owner, but it does not change a lesson.
alter table lesson_events drop constraint lesson_events_action_check;
alter table lesson_events add constraint lesson_events_action_check
    check (action in ('new', 'reinforce', 'narrow', 'replace', 'promote', 'edit', 'kill', 'rescope', 'demote', 'hold'));
