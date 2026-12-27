BEGIN READ ONLY;
SET LOCAL statement_timeout = '3s';
SELECT json_build_object(
  'sample_us', (extract(epoch FROM clock_timestamp()) * 1000000)::bigint,
  'system_id', system_identifier,
  'postmaster_us', (extract(epoch FROM pg_postmaster_start_time()) * 1000000)::bigint,
  'reset_us', (extract(epoch FROM stats_reset) * 1000000)::bigint,
  'timeline', left(pg_walfile_name(pg_current_wal_insert_lsn()), 8),
  'record_bytes', wal_bytes,
  'insert_bytes', pg_wal_lsn_diff(pg_current_wal_insert_lsn(), '0/0')
)
FROM pg_stat_wal CROSS JOIN pg_control_system()
WHERE NOT pg_is_in_recovery();
COMMIT;
