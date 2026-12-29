-- Claim a question notice before posting. A lost response never sends it twice.
alter table console_request
    add column phone_state text,
    add column phone_bot text;
