-- M2: episode vectors, cached by text hash so rebuilds never re-embed.
-- pgvector lives in `public`; the extension is installed by the NixOS config, never here.

create table embeddings (
    text_sha256 text not null,
    model       text not null,
    embedding   public.halfvec(2048) not null,
    created_at  timestamptz not null default now(),
    primary key (text_sha256, model)
);
create index embeddings_hnsw_idx on embeddings using hnsw (embedding public.halfvec_cosine_ops);

alter table episodes add column embed_sha256 text;
