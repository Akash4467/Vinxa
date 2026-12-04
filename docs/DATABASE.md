# Database schema

Status: implemented by migration `0001` and tested on PostgreSQL 18.1.

Conventions: `id uuid primary key`, `created_at` / `updated_at timestamptz not null` on every table,
times within a recording as `integer` milliseconds from its start. Enumerations are `text` with a
`CHECK`, which is easier to migrate than a PostgreSQL enum. Children of a meeting use
`ON DELETE CASCADE`. Minimum version: PostgreSQL 15 (`NULLS NOT DISTINCT`).

There is no `users` table: the specification asks for one only if user accounts are implemented.

```mermaid
erDiagram
  meetings ||--o{ audio_assets : has
  meetings ||--o{ processing_jobs : has
  meetings ||--o{ speakers : has
  meetings ||--o{ silence_intervals : has
  meetings ||--o{ transcript_segments : has
  processing_jobs |o--o{ transcript_segments : produced
  speakers |o--o{ transcript_segments : spoke
  transcript_segments ||--o{ transcript_words : has
  processing_jobs ||--o| meeting_summaries : produced
  meeting_summaries ||--o{ action_items : has
  transcript_segments |o--o{ action_items : grounds
  meetings ||--o{ meeting_questions : asked
  meetings ||--o{ crm_notes : sent
```

| Table | Columns | Constraints and indexes |
|---|---|---|
| `meetings` | title, source (`browser`,`upload`), status (`created`,`recording`,`processing`,`completed`,`failed`), language?, started_at?, ended_at?, duration_ms?, revision bigint default 0 | index (created_at desc), (status) |
| `audio_assets` | meeting_id, kind (`original`,`normalized`), relative_path, media_type, size_bytes | unique (meeting_id, kind); unique relative_path |
| `processing_jobs` | meeting_id, kind (`transcribe`,`summarize`), status (`queued`,`running`,`completed`,`failed`), step?, progress 0-100, attempts, error?, warnings jsonb, config jsonb (models and options actually used), heartbeat_at?, started_at?, completed_at? | index (status, created_at); partial unique (meeting_id, kind) where status in (`queued`,`running`) |
| `speakers` | meeting_id, job_id, label (`SPEAKER_00`), display_name? | unique (job_id, label) |
| `transcript_segments` | meeting_id, job_id? (NULL = live pass), seq, start_ms, end_ms, status (`provisional`,`final`), asr_text, first_pass_text? (first decoding when re-listened), normalized_text?, language?, avg_logprob?, no_speech_prob?, speaker_id?, revision | unique NULLS NOT DISTINCT (meeting_id, job_id, seq); index (meeting_id, revision), (job_id), (speaker_id); end_ms >= start_ms |
| `transcript_words` | segment_id, seq, text, start_ms, end_ms, probability?, aligner (`whisper`,`whisperx`) | unique (segment_id, seq) |
| `silence_intervals` | meeting_id, start_ms, end_ms, kind (`pause`,`device_skip`,`user_pause`,`gap`) | unique (meeting_id, kind, start_ms) |
| `meeting_summaries` | meeting_id, job_id, summary, topics jsonb, decisions jsonb, plans jsonb, questions jsonb (text, segment_ids, answer?, answer_segment_ids), model, dropped_items int | unique job_id |
| `crm_notes` | meeting_id, provider (`hubspot`), object_type (`contacts`,`companies`,`deals`), object_id, label, note_id | unique (meeting_id, provider, object_type, object_id) |
| `meeting_questions` | meeting_id, question, answer, found, segment_ids jsonb (not foreign keys: a reprocess replaces segments), model | index (meeting_id, created_at) |
| `action_items` | meeting_id, summary_id, segment_id?, text, owner?, due_text?, done bool | index (meeting_id), (summary_id), (segment_id) |
| `vocabulary_terms` | term, category (`company`,`product`,`technical`,`acronym`,`domain`), variants jsonb | unique lower(term) |

Notes:

- **Duplicates.** A repeated transcript event hits the unique key and becomes an upsert.
- **Finals are protected.** Upserts include `WHERE transcript_segments.status = 'provisional'`.
- **History is kept.** Reprocessing adds rows under a new `job_id`; old ones stay.
- **Pointer-free current view.** The newest completed `transcribe` job is looked up instead of stored
  on `meetings`, avoiding a circular foreign key.
- **Decisions, topics and questions** are JSONB because they are only read with their summary. Each
  entry holds its `segment_ids`. Action items get a table because they are edited individually.
- **`due_text`** stores the spoken words ("before Friday"); no date is invented from them.
- **Crash recovery.** A `running` job with a stale heartbeat is re-queued until an attempt limit.
- **Search** starts with `ILIKE`; a full-text or trigram index is added if measurements require it.

Migration `0005` (2026-12-04) dropped the `devices` table, `meetings.device_id` and the `device`
source when the ESP32 recorder was dropped. It refuses to run while a meeting still has source
`device`. The `device_skip` silence kind stays: it is the frame's "sender skipped silence" flag.

Migration `0006` (2026-12-04) added `crm_notes`: which CRM record received a meeting's notes.
