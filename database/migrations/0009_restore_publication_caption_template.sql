-- Restore the full title/duration/category caption for queued and existing posts.
UPDATE publications
SET caption = (
  SELECT substr(COALESCE(m.title, 'بدون عنوان'), 1, 500)
      || char(10) || char(10) || '⏱ مدت: '
      || CASE
        WHEN m.duration_seconds IS NULL OR m.duration_seconds <= 0 THEN 'نامشخص'
        ELSE printf('%02d:%02d:%02d',
          CAST(m.duration_seconds / 3600 AS INTEGER),
          CAST((m.duration_seconds / 60) % 60 AS INTEGER),
          CAST(m.duration_seconds % 60 AS INTEGER))
      END
      || char(10) || char(10) || '📂 دسته‌بندی: ' || substr(COALESCE(c.name, 'عمومی'), 1, 120)
      || char(10) || char(10) || '@Porn_Archive_18'
  FROM media m LEFT JOIN categories c ON c.id=m.category_id
  WHERE m.id=publications.media_id
)
WHERE status='pending';

-- Leave published captions NULL until the Worker has successfully edited Telegram caption
-- and restored its inline download keyboard. Scheduled runs process them in small batches.
UPDATE publications
SET caption=NULL, caption_sync_attempts=0
WHERE status='published' AND telegram_message_id IS NOT NULL;

INSERT INTO system_settings (key, value_json) VALUES ('caption_sync_pending', 'true')
ON CONFLICT(key) DO UPDATE SET value_json='true', updated_at=CURRENT_TIMESTAMP;
