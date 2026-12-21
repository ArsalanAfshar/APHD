-- Enforce the new 400 MiB maximum for every existing database as well as fresh installs.
UPDATE system_settings
SET value_json = '419430400', updated_at = CURRENT_TIMESTAMP
WHERE key = 'max_media_bytes'
  AND CAST(json_extract(value_json, '$') AS INTEGER) > 419430400;
