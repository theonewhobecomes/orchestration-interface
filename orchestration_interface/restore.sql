-- Execute as a lab owner in a new disposable database with both extensions enabled.
-- psql -X -qAt -v ON_ERROR_STOP=1 -d restore_lab -f orchestration_interface/restore.sql
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL statement_timeout = '20s';
LOAD 'age';
SET LOCAL search_path = ag_catalog, pg_catalog, public;
CREATE TEMP TABLE expected AS SELECT generate_series(1, 100) id;
CREATE TEMP TABLE restored AS SELECT id FROM expected WHERE id <= 98;
CREATE TEMP TABLE missing AS TABLE expected EXCEPT TABLE restored;

-- Fixed features only. The near record describes the row mismatch.
CREATE TEMP TABLE signals (source text PRIMARY KEY, features public.vector(3));
INSERT INTO signals VALUES ('request-1','[0,1,0]'), ('count-1','[1,0,0]');
DO $$
BEGIN
  PERFORM ag_catalog.create_graph('oi_restore_lab');
END $$;
CREATE TEMP TABLE evidence AS
  SELECT * FROM cypher('oi_restore_lab', $cy$
    CREATE (i:Incident {id:'restore-001'})-[:OBSERVED]->(e:Evidence {id:'count-1'})
  $cy$) AS (result agtype);
CREATE TEMP TABLE observed AS
  SELECT * FROM cypher('oi_restore_lab', $cy$
    MATCH (:Incident {id:'restore-001'})-[:OBSERVED]->(e:Evidence)
    RETURN e.id
  $cy$) AS (source agtype);

SELECT json_build_object(
  'incident', 'restore-001',
  'expected', (SELECT count(*) FROM expected),
  'recovered', (SELECT count(*) FROM restored),
  'missing', (SELECT json_agg(id ORDER BY id) FROM missing),
  'graph_source', (SELECT trim(both '"' from source::text) FROM observed),
  'nearest', (SELECT source FROM signals ORDER BY features <-> '[1,0,0]'::public.vector LIMIT 1),
  'server', current_setting('server_version_num'),
  'age', (SELECT extversion FROM pg_extension WHERE extname='age'),
  'vector', (SELECT extversion FROM pg_extension WHERE extname='vector')
);
ROLLBACK;
