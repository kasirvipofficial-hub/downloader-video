from __future__ import annotations

import logging
import os
import queue
import threading
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.db import (
    clear_source_path,
    create_job,
    delete_job,
    get_job,
    init_db,
    list_expired_files,
    list_jobs,
    mark_expired_jobs,
    update_job,
)
from app.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    DeleteResponse,
    DownloadRequest,
    ErrorResponse,
    FileResponse,
    JobListResponse,
    JobStatusResponse,
    TranscribeFromUrlRequest,
    TranscribeRequest,
    TranscribeResponse,
)
from app.services.media import (
    analyze_media,
    analyze_ytdlp,
    build_output_path,
    compute_expiry_iso,
    delete_file_if_exists,
    download_ytdlp,
    process_media,
    save_upload_file,
    transcribe_audio,
)

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")

settings.ensure_dirs()
web_dir = Path(__file__).resolve().parent / "web"
job_queue: queue.Queue[dict[str, str]] = queue.Queue()
transcribe_queue: queue.Queue[dict[str, str]] = queue.Queue()
worker_threads: list[threading.Thread] = []
transcribe_threads: list[threading.Thread] = []
cleanup_thread: threading.Thread | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _job_status_response(job: dict[str, object]) -> JobStatusResponse:
    # Always ensure source_url is present, even if None or missing
    source_url = job.get("source_url")
    if not source_url:
        source_url = "unknown"
    # Tentukan result_url jika public_path ada
    result_url = None
    public_path = job.get("public_path")
    if public_path:
        # Asumsi PUBLIC_BASE_URL sudah di-set di settings
        from app.config import settings
        result_url = settings.public_base_url.rstrip("/") + "/" + public_path.lstrip("/")
    resp = JobStatusResponse(
        job_id=str(job["id"]),
        status=str(job["status"]),
        output=str(job["output_kind"]),
        title=job.get("title"),
        media_type=job.get("media_type"),
        duration=job.get("duration"),
        progress_percent=int(job.get("progress_percent") or 0),
        error_message=job.get("error_message"),
        expires_at=job.get("expires_at"),
        created_at=job.get("created_at"),
        source_url=source_url,
        result_url=result_url,
    )
    # Return as dict to force all fields, including source_url, to be present
    return resp.model_dump(exclude_none=False)


def _resolve_source(job: dict[str, object]) -> str:
    source_kind = str(job.get("source_kind") or "remote")
    if source_kind == "upload":
        source_path = job.get("source_path")
        if not source_path:
            raise RuntimeError("Uploaded source file is missing.")
        return str(source_path)
    return str(job["source_url"])


def _validate_uuid(value: str) -> str:
    try:
        uuid.UUID(value)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid job ID format.")
    return value


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------

def worker_loop() -> None:
    while True:
        queued_job = job_queue.get()
        job_id = queued_job["job_id"]

        try:
            job = get_job(job_id)
            if not job:
                raise RuntimeError("Job record not found.")

            source_value = _resolve_source(job)
            output_kind = str(job["output_kind"])
            source_kind = str(job.get("source_kind") or "remote")

            # Try yt-dlp for remote URLs, fall back to ffprobe
            use_ytdlp = False
            metadata = None
            if source_kind == "remote":
                metadata = analyze_ytdlp(source_value)
                use_ytdlp = metadata is not None
            if metadata is None:
                metadata = analyze_media(source_value)

            update_job(
                job_id,
                status="processing",
                title=metadata.title,
                media_type=metadata.media_type,
                duration=metadata.duration,
                progress_percent=20,
            )

            if output_kind == "mp3" and "mp3" not in metadata.supported_outputs:
                raise RuntimeError("Source media does not expose an audio stream for MP3 output.")
            if output_kind == "video" and metadata.media_type != "video":
                raise RuntimeError("Source media is not a video stream.")

            destination, public_path = build_output_path(job_id, output_kind)

            if use_ytdlp:
                _last_reported = [20]

                def _on_progress(pct: int) -> None:
                    mapped = 20 + int(pct * 0.75)  # 20-95 range
                    if mapped - _last_reported[0] >= 5:  # update every 5%
                        _last_reported[0] = mapped
                        update_job(job_id, progress_percent=mapped)

                download_ytdlp(source_value, output_kind, destination, progress_callback=_on_progress)
            else:
                update_job(job_id, progress_percent=60)
                process_media(source_value, output_kind, destination)

            update_job(
                job_id,
                status="completed",
                progress_percent=100,
                file_path=str(destination),
                public_path=public_path,
                expires_at=compute_expiry_iso(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Job failed: %s", job_id)
            update_job(job_id, status="failed", error_message=str(exc), progress_percent=100)
        finally:
            current_job = get_job(job_id)
            if current_job and current_job.get("source_kind") == "upload":
                delete_file_if_exists(current_job.get("source_path"))
                clear_source_path(job_id)
            job_queue.task_done()


def transcribe_worker_loop() -> None:
    while True:
        queued_job = transcribe_queue.get()
        job_id = queued_job["job_id"]

        try:
            job = get_job(job_id)
            if not job:
                raise RuntimeError("Job record not found.")

            source_job_id = job.get("source_url") or ""  # stores source job_id or URL
            language = job.get("media_type")  # we repurpose media_type to carry language
            source_kind = str(job.get("source_kind") or "remote")

            # Determine audio source file
            if source_kind == "transcribe_job":
                # Transcribe from an existing completed job
                source_job = get_job(source_job_id)
                if not source_job:
                    raise RuntimeError(f"Source job {source_job_id} not found.")
                if source_job["status"] != "completed":
                    raise RuntimeError(f"Source job {source_job_id} is not completed (status={source_job['status']}).")
                audio_path = source_job.get("file_path")
                if not audio_path or not Path(audio_path).exists():
                    raise RuntimeError("Source job file not found on disk.")
                title = source_job.get("title") or "Untitled"
                duration = source_job.get("duration")
            elif source_kind == "transcribe_url":
                # Download first, then transcribe
                url = source_job_id
                metadata = analyze_ytdlp(url)
                if metadata is None:
                    metadata = analyze_media(url)
                title = metadata.title
                duration = metadata.duration

                update_job(job_id, status="processing", title=title, duration=duration, progress_percent=10)

                # Download to tmp as mp3 for faster transcription
                audio_dest = settings.tmp_dir / f"{job_id}_dl.mp3"
                try:
                    download_ytdlp(url, "mp3", audio_dest)
                except Exception:
                    process_media(url, "mp3", audio_dest)
                audio_path = str(audio_dest)
            else:
                raise RuntimeError("Invalid transcribe source kind.")

            update_job(job_id, status="processing", title=title, duration=duration, progress_percent=30)

            # Run transcription
            lang_param = language if language and language != "auto" else None
            result = transcribe_audio(str(audio_path), job_id, language=lang_param)

            update_job(
                job_id,
                status="completed",
                progress_percent=100,
                title=title,
                duration=result.get("duration") or duration,
                file_path=result["srt_path"],
                public_path=result["srt_public"],
                error_message=result.get("language"),  # store detected language here
                expires_at=compute_expiry_iso(),
            )
        except Exception as exc:
            logger.exception("Transcribe job failed: %s", job_id)
            update_job(job_id, status="failed", error_message=str(exc), progress_percent=100)
        finally:
            # Clean up temp download file if exists
            current_job = get_job(job_id)
            if current_job and current_job.get("source_kind") == "transcribe_url":
                delete_file_if_exists(settings.tmp_dir / f"{job_id}_dl.mp3")
            transcribe_queue.task_done()


def cleanup_loop() -> None:
    while True:
        now_iso = datetime.now(timezone.utc).isoformat()
        expired_files = list_expired_files(now_iso)
        for item in expired_files:
            file_path = item.get("file_path")
            if file_path and os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except OSError:
                    logger.warning("Failed to delete expired file: %s", file_path)
            if item.get("source_kind") == "upload":
                delete_file_if_exists(item.get("source_path"))
        mark_expired_jobs(now_iso)
        time.sleep(settings.cleanup_interval_seconds)


# ---------------------------------------------------------------------------
# Lifespan (replaces deprecated @app.on_event)
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(application: FastAPI):
    # Startup
    init_db()
    global cleanup_thread
    if not worker_threads:
        for _ in range(settings.max_workers):
            t = threading.Thread(target=worker_loop, daemon=True)
            t.start()
            worker_threads.append(t)
    if not transcribe_threads:
        t = threading.Thread(target=transcribe_worker_loop, daemon=True)
        t.start()
        transcribe_threads.append(t)
    if cleanup_thread is None:
        cleanup_thread = threading.Thread(target=cleanup_loop, daemon=True)
        cleanup_thread.start()
    logger.info("Workers=%d  RateLimit=%d rpm  Auth=%s", settings.max_workers, settings.rate_limit_rpm, "on" if settings.api_key else "off")
    yield
    # Shutdown — daemon threads stop automatically


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Video Downloader API",
    version="1.0.0",
    description="Download video/audio dari YouTube, TikTok, Instagram, Facebook, Twitter/X, dan 1000+ platform lainnya.",
    lifespan=lifespan,
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
)

# -- CORS --
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -- Security headers + Request-ID middleware --
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response


app.add_middleware(SecurityHeadersMiddleware)


# -- Simple in-memory rate limiter --
_rate_buckets: dict[str, list[float]] = defaultdict(list)
_rate_lock = threading.Lock()


def _check_rate_limit(request: Request) -> None:
    if settings.rate_limit_rpm <= 0:
        return
    client_ip = request.client.host if request.client else "unknown"
    now = time.time()
    window = 60.0
    with _rate_lock:
        bucket = _rate_buckets[client_ip]
        # evict old entries
        _rate_buckets[client_ip] = bucket = [t for t in bucket if now - t < window]
        if len(bucket) >= settings.rate_limit_rpm:
            raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again later.")
        bucket.append(now)


# -- Optional API key dependency --
def _check_api_key(request: Request) -> None:
    if not settings.api_key:
        return  # auth disabled
    # Allow the web UI and static assets without auth
    if request.url.path in ("/", "/health") or request.url.path.startswith(("/assets/", "/files/")):
        return
    token = request.headers.get("X-API-Key") or request.query_params.get("api_key") or ""
    if token != settings.api_key:
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


# -- Global exception handler --
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", None)
    logger.exception("Unhandled error [%s]: %s", request_id, exc)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_error", "detail": "An unexpected error occurred.", "request_id": request_id},
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": "request_error", "detail": exc.detail, "request_id": request_id},
    )


# -- Mount static --
app.mount("/files", StaticFiles(directory=settings.storage_dir), name="files")
app.mount("/assets", StaticFiles(directory=web_dir), name="assets")


# ===================================================================
#  ENDPOINTS
# ===================================================================

# --- Health / UI ---

@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index() -> str:
    return (web_dir / "index.html").read_text(encoding="utf-8")


# --- Analyze ---

@app.post(
    "/api/v1/analyze",
    response_model=AnalyzeResponse,
    tags=["analyze"],
    summary="Analyze a remote URL",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    url_str = str(request.url)
    try:
        metadata = analyze_ytdlp(url_str)
        if metadata is None:
            metadata = analyze_media(url_str)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = str(uuid.uuid4())
    create_job(job_id, url_str, "analyze", status="completed")
    update_job(
        job_id,
        title=metadata.title,
        media_type=metadata.media_type,
        duration=metadata.duration,
        progress_percent=100,
    )
    return AnalyzeResponse(
        job_id=job_id,
        source_url=url_str,
        source_kind="remote",
        title=metadata.title,
        duration=metadata.duration,
        media_type=metadata.media_type,
        supported_outputs=metadata.supported_outputs,
    )


@app.post(
    "/api/v1/analyze/upload",
    response_model=AnalyzeResponse,
    tags=["analyze"],
    summary="Analyze an uploaded file",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
async def analyze_upload(file: UploadFile = File(...)) -> AnalyzeResponse:
    job_id = str(uuid.uuid4())
    try:
        source_path = await save_upload_file(job_id, file)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    try:
        metadata = analyze_media(str(source_path))
    except Exception as exc:  # noqa: BLE001
        delete_file_if_exists(source_path)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    create_job(job_id, file.filename or source_path.name, "analyze", status="completed", source_kind="upload")
    update_job(
        job_id,
        title=metadata.title,
        media_type=metadata.media_type,
        duration=metadata.duration,
        progress_percent=100,
    )
    delete_file_if_exists(source_path)
    return AnalyzeResponse(
        job_id=job_id,
        source_url=file.filename or source_path.name,
        source_kind="upload",
        title=metadata.title,
        duration=metadata.duration,
        media_type=metadata.media_type,
        supported_outputs=metadata.supported_outputs,
    )


# --- Download ---

@app.post(
    "/api/v1/download",
    response_model=JobStatusResponse,
    status_code=202,
    tags=["download"],
    summary="Start a download/transcode job from URL",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def download(request: DownloadRequest) -> JobStatusResponse:
    job_id = str(uuid.uuid4())
    create_job(job_id, str(request.url), request.output, status="queued")
    job_queue.put({"job_id": job_id})
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=500, detail="Failed to create job")
    return _job_status_response(job)


@app.post(
    "/api/v1/download/upload",
    response_model=JobStatusResponse,
    status_code=202,
    tags=["download"],
    summary="Start a transcode job from uploaded file",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
async def download_upload(
    file: UploadFile = File(...),
    output: str = Form("video"),
) -> JobStatusResponse:
    if output not in {"video", "mp3"}:
        raise HTTPException(status_code=400, detail="Output must be either 'video' or 'mp3'.")

    job_id = str(uuid.uuid4())
    try:
        source_path = await save_upload_file(job_id, file)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    # Always set source_url for upload jobs (for deduplication/search)
    upload_source_url = f"uploaded:{file.filename or source_path.name}"
    create_job(
        job_id,
        upload_source_url,
        output,
        status="queued",
        source_kind="upload",
        source_path=str(source_path),
    )
    job_queue.put({"job_id": job_id})
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=500, detail="Failed to create job")
    return _job_status_response(job)


# --- Job management ---

@app.get(
    "/api/v1/jobs",
    tags=["jobs"],
    summary="List jobs (paginated)",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def list_jobs_endpoint(
    page: int = Query(1, ge=1, description="Page number"),
    per_page: int = Query(20, ge=1, le=100, description="Items per page"),
):
    items, total = list_jobs(page=page, per_page=per_page)
    job_dicts = []
    for j in items:
        job = _job_status_response(j)
        # Guarantee source_url is present in the final dict
        if not job.get("source_url"):
            job["source_url"] = "unknown"
        job_dicts.append(job)
    return JSONResponse(content={
        "items": job_dicts,
        "total": total,
        "page": page,
        "per_page": per_page,
    })


@app.get(
    "/api/v1/status/{job_id}",
    response_model=JobStatusResponse,
    response_model_exclude_none=False,
    tags=["jobs"],
    summary="Get job status",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def status(job_id: str) -> JobStatusResponse:
    _validate_uuid(job_id)
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_status_response(job)


@app.get(
    "/api/v1/file/{job_id}",
    response_model=FileResponse,
    tags=["jobs"],
    summary="Get download link for completed job",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def file(job_id: str) -> FileResponse:
    _validate_uuid(job_id)
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "completed":
        return FileResponse(job_id=job_id, status=str(job["status"]))
    public_path = job.get("public_path")
    return FileResponse(
        job_id=job_id,
        status=str(job["status"]),
        download_url=settings.public_url(str(public_path)) if public_path else None,
        expires_at=job.get("expires_at"),
    )


@app.delete(
    "/api/v1/jobs/{job_id}",
    response_model=DeleteResponse,
    tags=["jobs"],
    summary="Delete a job and its file",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def delete_job_endpoint(job_id: str) -> DeleteResponse:
    _validate_uuid(job_id)
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    # Clean up files
    delete_file_if_exists(job.get("file_path"))
    delete_file_if_exists(job.get("source_path"))
    deleted = delete_job(job_id)
    return DeleteResponse(job_id=job_id, deleted=deleted)


# --- Transcribe ---

def _transcribe_status_response(job: dict[str, object]) -> TranscribeResponse:
    """Build TranscribeResponse from a job dict."""
    srt_url = None
    vtt_url = None
    txt_url = None
    if job["status"] == "completed":
        srt_public = job.get("public_path")
        if srt_public:
            srt_url = settings.public_url(str(srt_public))
            base = str(srt_public).rsplit(".", 1)[0]
            vtt_url = settings.public_url(f"{base}.vtt")
            txt_url = settings.public_url(f"{base}.txt")

    return TranscribeResponse(
        job_id=str(job["id"]),
        status=str(job["status"]),
        progress_percent=int(job.get("progress_percent") or 0),
        title=job.get("title"),
        language=job.get("error_message") if job["status"] == "completed" else None,
        duration=job.get("duration"),
        srt_url=srt_url,
        vtt_url=vtt_url,
        txt_url=txt_url,
        error_message=job.get("error_message") if job["status"] == "failed" else None,
        created_at=job.get("created_at"),
    )


@app.post(
    "/api/v1/transcribe",
    response_model=TranscribeResponse,
    status_code=202,
    tags=["transcribe"],
    summary="Generate SRT subtitles from a completed download job",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def transcribe_from_job(request: TranscribeRequest) -> TranscribeResponse:
    _validate_uuid(request.job_id)
    source_job = get_job(request.job_id)
    if not source_job:
        raise HTTPException(status_code=404, detail="Source job not found.")
    if source_job["status"] != "completed":
        raise HTTPException(status_code=400, detail="Source job is not completed yet.")

    job_id = str(uuid.uuid4())
    create_job(
        job_id,
        request.job_id,  # source_url stores the source job ID
        "srt",
        status="queued",
        source_kind="transcribe_job",
    )
    # Store language in media_type field temporarily
    if request.language:
        update_job(job_id, media_type=request.language)

    transcribe_queue.put({"job_id": job_id})
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=500, detail="Failed to create job")
    return _transcribe_status_response(job)


@app.post(
    "/api/v1/transcribe/url",
    response_model=TranscribeResponse,
    status_code=202,
    tags=["transcribe"],
    summary="Download from URL and generate SRT subtitles",
    dependencies=[Depends(_check_api_key), Depends(_check_rate_limit)],
)
def transcribe_from_url(request: TranscribeFromUrlRequest) -> TranscribeResponse:
    job_id = str(uuid.uuid4())
    create_job(
        job_id,
        str(request.url),
        "srt",
        status="queued",
        source_kind="transcribe_url",
    )
    if request.language:
        update_job(job_id, media_type=request.language)

    transcribe_queue.put({"job_id": job_id})
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=500, detail="Failed to create job")
    return _transcribe_status_response(job)
