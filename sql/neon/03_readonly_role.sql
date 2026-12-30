-- 03_readonly_role.sql: the website's own database role, which can only read.
--
-- Why: on Supabase the site used the anon key, and Row Level Security stopped it
-- writing. Neon has no anon key. So we make a second database user that is granted
-- SELECT and nothing else. The site's connection string (NEON_READONLY_URL) uses it;
-- the laptop scripts keep using the owner URL (NEON_DATABASE_URL).
--
-- __RO_PASSWORD__ is filled in by scripts/neon_setup.py with a freshly generated
-- password, which it writes straight into .env. The password is never printed.
-- Run once, after 01_schema.sql and 02_search_fns.sql:  python scripts/neon_setup.py

-- The role. NOCREATEDB / NOCREATEROLE / NOINHERIT: it gets nothing but what we grant below.
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'gcc_readonly') then
        create role gcc_readonly login password __RO_PASSWORD__
            nocreatedb nocreaterole noinherit;
    else
        alter role gcc_readonly with login password __RO_PASSWORD__
            nocreatedb nocreaterole noinherit;
    end if;
end
$$;

-- Connect, and see the public schema, but not create anything in it.
grant connect on database neondb to gcc_readonly;
grant usage   on schema public  to gcc_readonly;
revoke create on schema public from gcc_readonly;

-- Read the three tables. No insert, update, delete, truncate.
grant select on gccs, articles, signals to gcc_readonly;

-- Run the search functions (they are SECURITY INVOKER, so they still only read).
grant execute on function or_tsquery(text)                                  to gcc_readonly;
grant execute on function article_semantic_search(vector, int)              to gcc_readonly;
grant execute on function article_keyword_search(text, int)                 to gcc_readonly;
grant execute on function article_hybrid_search(text, vector, int, int)     to gcc_readonly;

-- The id sequences stay off limits: no usage grant, so nextval() fails too.
