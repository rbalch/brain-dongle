-- Bind the original private prompt to its current display without retaining a second draft.
alter table console_request add column phone_review jsonb;
