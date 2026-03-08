# Single-Container Media API Plan

## 1. Tujuan Produk

Membangun API ingest dan transcode media yang:

- Menganalisis media dari direct URL atau stream yang didukung FFmpeg.
- Menganalisis media dari upload file lokal.
- Menjalankan transcode ke MP4 atau MP3 secara asynchronous.
- Menyimpan hasil sementara secara lokal dalam satu container.
- Siap dipakai oleh web, mobile, atau partner API pada deployment single-node.
- Siap dipakai oleh web, mobile, atau partner API.

Catatan operasional:

- MVP ini tidak mengandalkan extractor situs pihak ketiga dan tidak membutuhkan service eksternal.

## 2. Prinsip Desain

- Fast path untuk analisis metadata.
- Slow path untuk download dipindah ke worker queue.
- Stateless API service supaya mudah diskalakan horizontal.
- Worker idempotent supaya aman saat retry.
- File storage dipisah dari compute node.
- Observability dari hari pertama: metrics, logs, tracing.
- Graceful degradation: bila satu extractor gagal, platform lain tetap sehat.

## 3. Arsitektur Target

```text
Client Apps
   |
   v
FastAPI API Service
   |
  +--> Internal Worker Queue
  |
  +--> SQLite (jobs, metadata, audit)
   |
   v
Background Worker Threads
  |
  +--> Metadata Extractor (ffprobe)
  +--> Media Processor (ffmpeg transcode)
  +--> Local File Publisher
   |
   v
Local Storage Volume
```

## 4. Service Breakdown

### API Service

Tanggung jawab:

- Validasi URL input.
- Menerima multipart upload.
- Buat job transcode.
- Baca status job.
- Kembalikan metadata analisis.
- Serve file hasil dari local storage.

Tech:

- FastAPI
- Pydantic v2
- SQLite untuk phase awal
- Internal queue berbasis thread

### Worker Service

Tanggung jawab:

- Extract metadata memakai ffprobe.
- Proses input media dari URL.
- Transcode ke MP4 atau MP3.
- Simpan hasil ke local storage.
- Update status job.

Tech:

- Python worker thread
- FFmpeg

### Storage Service

Pilihan awal:

- Local filesystem volume di dalam Docker.

Struktur file:

```text
/data/tmp/{job_id}.{ext}
/data/storage/{job_id}.mp4
/data/storage/{job_id}.mp3
```

### Shared Module

Isi:

- Konstanta status job.
- Schema bersama.
- Utility logging.
- URL validation.
- Error normalization.

## 5. Data Model Inti

Catatan untuk SQLite:

- Gunakan SQLite untuk MVP dan single-node deployment.
- Aktifkan WAL mode agar read/write concurrency lebih baik.
- Simpan file database di volume persisten, misalnya `/data/app.db`.
- Saat traffic dan jumlah worker meningkat, migrasikan ke PostgreSQL atau MariaDB tanpa mengubah kontrak API.

### Table: jobs

- id (UUID)
- source_url (TEXT)
- platform (VARCHAR)
- request_type (ENUM: analyze, video, audio)
- requested_format (VARCHAR, nullable)
- status (ENUM: queued, processing, completed, failed, expired)
- progress_percent (INT)
- title (TEXT, nullable)
- thumbnail_url (TEXT, nullable)
- storage_key (TEXT, nullable)
- cdn_url (TEXT, nullable)
- error_code (VARCHAR, nullable)
- error_message (TEXT, nullable)
- created_at (TIMESTAMP)
- updated_at (TIMESTAMP)
- expires_at (TIMESTAMP)

### Table: media_formats

- id (INTEGER PRIMARY KEY AUTOINCREMENT)
- job_id (UUID / FK jobs.id)
- format_id (VARCHAR)
- ext (VARCHAR)
- quality_label (VARCHAR)
- resolution (VARCHAR)
- acodec (VARCHAR)
- vcodec (VARCHAR)
- filesize_estimate (BIGINT, nullable)

### Table: api_keys

- id (UUID)
- name (VARCHAR)
- key_hash (TEXT)
- is_active (BOOLEAN)
- rate_limit_per_minute (INT)
- created_at (TIMESTAMP)

## 6. API Contract V1

### POST /api/v1/analyze

Request:

```json
{
  "url": "https://youtube.com/watch?v=xxxx"
}
```

Response:

```json
{
  "job_id": "uuid",
  "platform": "youtube",
  "title": "video title",
  "duration": 123,
  "thumbnail": "https://...",
  "formats": [
    {
      "format_id": "18",
      "ext": "mp4",
      "quality": "360p",
      "has_audio": true,
      "has_video": true,
      "filesize_estimate": 12345678
    }
  ]
}
```

### POST /api/v1/download

Request:

```json
{
  "url": "https://youtube.com/watch?v=xxxx",
  "format_id": "22",
  "output": "video"
}
```

Atau untuk audio:

```json
{
  "url": "https://youtube.com/watch?v=xxxx",
  "output": "mp3",
  "audio_bitrate": "192k"
}
```

Response:

```json
{
  "job_id": "uuid",
  "status": "queued"
}
```

### GET /api/v1/status/{job_id}

Response:

```json
{
  "job_id": "uuid",
  "status": "processing",
  "progress_percent": 70,
  "title": "video title",
  "platform": "youtube"
}
```

### GET /api/v1/file/{job_id}

Response saat selesai:

```json
{
  "job_id": "uuid",
  "status": "completed",
  "download_url": "https://cdn.example.com/videos/youtube/...mp4",
  "expires_at": "2026-03-09T10:00:00Z"
}
```

## 7. Workflow Detail

### Analyze flow

1. Client kirim URL.
2. API validasi URL dan deteksi platform.
3. API panggil yt-dlp dalam info mode atau delegasikan ke worker ringan.
4. API simpan metadata dan format list.
5. API balikan format yang tersedia.

### Upload analyze flow

1. Client upload file multipart.
2. API simpan file sementara ke `/data/tmp`.
3. API panggil ffprobe untuk membaca metadata.
4. API hapus file sementara.
5. API balikan metadata hasil analisis.

### Download flow

1. Client memilih format atau output audio.
2. API membuat job dan push ke Redis queue.
3. Worker mengambil job.
4. Worker mengeksekusi yt-dlp dengan format yang dipilih.
5. Bila adaptive stream, ffmpeg merge audio dan video.
6. Bila output MP3, ffmpeg extract dan transcode audio.
7. Worker upload file ke object storage.
8. Worker update status job dan CDN URL.
9. Client polling status atau mengambil file saat job selesai.

### Upload transcode flow

1. Client upload file multipart.
2. API simpan file sementara dan buat job queued.
3. Worker mengambil job dan membaca file sementara.
4. Worker menjalankan ffmpeg ke output MP4 atau MP3.
5. Worker simpan output ke `/data/storage`.
6. Worker hapus file source sementara.
7. Client polling status lalu mengambil file hasil.

## 8. Strategi Platform Support

### Fase awal platform

- YouTube
- TikTok
- Instagram
- X/Twitter
- Facebook

### Pendekatan teknis

- Jadikan yt-dlp sebagai engine utama, bukan membuat extractor custom di awal.
- Simpan adapter per platform hanya untuk normalisasi hasil, validasi URL, dan fallback khusus bila memang diperlukan.
- Hindari custom scraper lebih awal karena biaya maintenance-nya tinggi.

### Aturan fallback

- Fallback 1: retry dengan extractor args yang berbeda.
- Fallback 2: retry dengan proxy pool untuk platform tertentu.
- Fallback 3: tandai extractor degraded dan kirim error yang ternormalisasi.

## 9. Scaling Plan

### Horizontal scale

- API service tetap bisa direplikasi, tetapi untuk SQLite fase awal lebih aman jalankan satu instance API writer.
- Worker dibagi berdasarkan queue class: analyze, download, audio, cleanup.
- Redis dipisah dari node API/worker, sedangkan SQLite disimpan di persistent volume yang hanya dipakai node utama.

### Queue separation

- `analyze_queue`: job ringan, latency-sensitive.
- `download_queue`: job video umum.
- `audio_queue`: MP3 extraction.
- `retry_queue`: retry terkontrol.
- `cleanup_queue`: hapus file expired.

### Concurrency guideline awal

- API: 1 instance untuk MVP SQLite.
- Worker analyze: concurrency tinggi, CPU rendah.
- Worker download: concurrency moderat, bandwidth tinggi.
- Worker ffmpeg: concurrency rendah, CPU tinggi.

### Bottleneck utama

- Network egress.
- IOPS storage sementara.
- CPU untuk ffmpeg.
- Rate limit platform sumber.
- Lock contention SQLite bila terlalu banyak write paralel.

### Kapan SQLite cukup

- Cocok untuk development, internal tool, atau MVP dengan satu node utama.
- Cocok bila jumlah write status job masih moderat.
- Tidak ideal untuk multi-node active-active dengan write tinggi.

## 10. Reliability Plan

- Job idempotency key untuk mencegah duplikasi download identik dalam jangka pendek.
- Retry terbatas untuk error transient.
- Dead-letter queue untuk job gagal permanen.
- Timeout per tahap: metadata, download, processing, upload.
- Cleanup file lokal walau job gagal.
- Simpan artifact sementara di direktori terisolasi per job.

## 11. Security dan Abuse Control

- API key wajib untuk production.
- Rate limit per IP dan per API key.
- Allowlist domain atau denylist domain bila perlu.
- Validasi scheme URL hanya `http` dan `https`.
- Blok URL internal untuk mencegah SSRF.
- Scan input filename dan sanitasi path.
- Presigned URL atau CDN signed URL bila file sensitif.
- Auto-delete file setelah TTL, misalnya 12 jam.

Catatan:

- Strategi seperti cookies, proxy pool, dan rotasi user-agent harus diperlakukan sebagai konfigurasi operasional yang diaudit ketat dan disesuaikan dengan kebijakan penggunaan yang sah.

## 12. Observability

Metrics minimum:

- request count per endpoint
- API latency p50/p95/p99
- queue depth per queue
- job success rate
- job failure rate per platform
- download duration
- ffmpeg duration
- storage upload duration

Logging minimum:

- request_id
- job_id
- platform
- extractor result
- retry count
- normalized error code

Stack:

- Prometheus
- Grafana
- Loki atau ELK
- OpenTelemetry opsional untuk tracing

## 13. Deployment Plan

### Development

- Docker Compose
- Services: api, worker, redis, minio

### Production awal

- VPS atau single VM lebih realistis untuk stack SQLite.
- Nginx sebagai reverse proxy.
- Redis terpisah untuk queue.
- S3/MinIO + Cloudflare CDN.
- Jika sudah butuh multi-instance API, saat itu pindah ke DB server seperti PostgreSQL atau MariaDB.

### Resource baseline

- API node: 2 vCPU, 2-4 GB RAM
- Worker download node: 4 vCPU, 8 GB RAM
- Worker ffmpeg node: 4-8 vCPU, 8-16 GB RAM

## 14. Struktur Project yang Disarankan

```text
video-downloader/
├── services/
│   ├── api/
│   │   ├── app/
│   │   │   ├── main.py
│   │   │   ├── core/
│   │   │   ├── routes/
│   │   │   ├── schemas/
│   │   │   ├── services/
│   │   │   └── db/
│   │   └── Dockerfile
│   └── worker/
│       ├── app/
│       │   ├── tasks/
│       │   ├── extractors/
│       │   ├── downloaders/
│       │   ├── processors/
│       │   ├── storage/
│       │   └── core/
│       └── Dockerfile
├── packages/
│   └── shared/
│       ├── models/
│       ├── enums/
│       └── utils/
├── infra/
│   ├── docker-compose.yml
│   ├── k8s/
│   ├── nginx/
│   └── monitoring/
├── scripts/
├── docs/
└── tests/
```

## 15. Roadmap Implementasi

### Phase 0: Foundations

- Setup monorepo structure.
- Docker Compose lokal.
- FastAPI skeleton.
- Celery skeleton.
- Redis, SQLite, MinIO.
- Health check dan logging dasar.

Deliverable:

- `POST /analyze` dummy
- `POST /download` enqueue dummy
- `GET /status/{id}` dari database

### Phase 1: MVP Download

- Integrasi ffprobe metadata extraction.
- Integrasi ffmpeg transcode.
- File publish dari local storage.
- Endpoint file result.

Deliverable:

- Support direct media URL terlebih dahulu.
- Output MP4 dan MP3.

### Phase 2: Multi-platform

- Tambah upload file lokal.
- Tambah signed URL atau auth sederhana.
- Tambah metadata cache.

Deliverable:

- Input lokal dan remote stabil.
- Dashboard metrics dasar.

### Phase 3: Production Hardening

- API key management.
- Rate limiting.
- Retry/dead-letter queue.
- Cleanup service.
- CDN integration.
- Autoscaling.

Deliverable:

- Siap traffic production awal.

### Phase 4: Optimization

- Cache hasil analyze.
- Dedup job berdasarkan URL + format.
- Queue prioritization.
- Migrasi ke external queue dan DB bila throughput meningkat.

Deliverable:

- Cost per job lebih rendah.
- Throughput naik.

## 16. Prioritas Teknis yang Benar

Urutan yang sebaiknya diikuti:

1. Buat pipeline download end-to-end untuk satu platform dulu.
2. Pastikan storage, cleanup, dan observability benar.
3. Baru tambah platform satu per satu.
4. Baru optimasi scale dan caching.

Kesalahan umum yang perlu dihindari:

- Menjalankan transcode sinkron di request thread.
- Menyimpan file lokal tanpa TTL cleanup.
- Memaksa SQLite untuk multi-node write-heavy deployment tanpa rencana migrasi.
- Menambah service eksternal terlalu dini untuk kebutuhan MVP single-container.
- Tidak menyimpan error code yang ternormalisasi.

## 17. Keputusan Awal yang Saya Rekomendasikan

- Bahasa utama: Python.
- API: FastAPI.
- Queue: internal in-process queue.
- Metadata dan job store: SQLite untuk MVP.
- Media analysis: ffprobe.
- Media processing: FFmpeg.
- Storage: local volume.
- Deployment awal: Docker Compose atau single VM, lalu migrasi DB bila scale sudah menuntut.

## 18. Next Build Step

Jika implementasi dimulai sekarang, urutan kerja paling efisien adalah:

1. Scaffold monorepo dan Docker Compose.
2. Buat schema database `jobs`.
3. Implement `POST /api/v1/analyze` untuk YouTube.
4. Implement enqueue `POST /api/v1/download`.
5. Implement worker download + upload MinIO.
6. Implement `GET /api/v1/status/{job_id}` dan `GET /api/v1/file/{job_id}`.
7. Tambah MP3 extraction.
8. Tambah monitoring dan cleanup.
9. Tambah platform lain.
```