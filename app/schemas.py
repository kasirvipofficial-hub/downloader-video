from __future__ import annotations

from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Error
# ---------------------------------------------------------------------------

class ErrorResponse(BaseModel):
    error: str
    detail: str
    request_id: str | None = None


# ---------------------------------------------------------------------------
# Analyze
# ---------------------------------------------------------------------------

class AnalyzeRequest(BaseModel):
    url: AnyHttpUrl = Field(description="URL from YouTube, TikTok, Instagram, Facebook, Twitter/X, or a direct media URL.")


class AnalyzeResponse(BaseModel):
    job_id: str
    source_url: str
    source_kind: str
    title: str
    duration: float | None
    media_type: Literal["video", "audio", "unknown"]
    supported_outputs: list[str]


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

class DownloadRequest(BaseModel):
    url: AnyHttpUrl = Field(description="URL from YouTube, TikTok, Instagram, Facebook, Twitter/X, or a direct media URL.")
    output: Literal["video", "mp3"] = Field(default="video")


# ---------------------------------------------------------------------------
# Job status & file
# ---------------------------------------------------------------------------

class JobStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: str
    status: Literal["queued", "processing", "completed", "failed", "expired"]
    output: str
    title: str | None = None
    media_type: str | None = None
    duration: float | None = None
    progress_percent: int = Field(ge=0, le=100)
    error_message: str | None = None
    expires_at: str | None = None
    created_at: str | None = None
    source_url: str | None = None
    result_url: str | None = None



class FileResponse(BaseModel):
    job_id: str
    status: str
    download_url: str | None = None
    expires_at: str | None = None


# ---------------------------------------------------------------------------
# List jobs
# ---------------------------------------------------------------------------

class JobListResponse(BaseModel):
    items: list[JobStatusResponse]
    total: int
    page: int
    per_page: int


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

class DeleteResponse(BaseModel):
    job_id: str
    deleted: bool


# ---------------------------------------------------------------------------
# Transcribe
# ---------------------------------------------------------------------------

class TranscribeRequest(BaseModel):
    job_id: str = Field(description="Job ID of a completed download to transcribe.")
    language: str | None = Field(default=None, description="Language code (e.g. 'en', 'id'). Auto-detect if omitted.")


class TranscribeFromUrlRequest(BaseModel):
    url: AnyHttpUrl = Field(description="URL to download and transcribe.")
    language: str | None = Field(default=None, description="Language code (e.g. 'en', 'id'). Auto-detect if omitted.")


class TranscribeSegment(BaseModel):
    start: float
    end: float
    text: str


class TranscribeResponse(BaseModel):
    job_id: str
    status: Literal["queued", "processing", "completed", "failed", "expired"]
    progress_percent: int = Field(ge=0, le=100)
    title: str | None = None
    language: str | None = None
    duration: float | None = None
    srt_url: str | None = None
    vtt_url: str | None = None
    txt_url: str | None = None
    error_message: str | None = None
    created_at: str | None = None
