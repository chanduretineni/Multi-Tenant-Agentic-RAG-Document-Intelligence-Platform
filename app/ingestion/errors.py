from __future__ import annotations

from botocore.exceptions import ClientError
from sqlalchemy.exc import OperationalError

from app.providers.errors import PermanentProviderError, TransientProviderError


class IngestionError(Exception):
    """Base class for errors raised while ingesting a document."""


class TransientIngestionError(IngestionError):
    """Retryable failure (network blip, throttling, DB connectivity)."""


class PermanentIngestionError(IngestionError):
    """Non-retryable failure: retrying cannot change the outcome."""


class CorruptDocument(PermanentIngestionError):
    """The file could not be opened or decoded."""


class NoExtractableText(PermanentIngestionError):
    """The document has no usable text layer (e.g. scanned PDF; OCR is out of scope)."""


class UnsupportedFileType(PermanentIngestionError):
    """The stored object is neither a PDF nor Markdown."""


_TRANSIENT_S3_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "RequestLimitExceeded",
        "SlowDown",
        "RequestTimeout",
        "RequestTimeoutException",
        "InternalError",
        "ServiceUnavailable",
    }
)
_PERMANENT_S3_CODES = frozenset({"NoSuchKey", "NoSuchBucket", "404", "NotFound"})


def is_permanent(exc: BaseException) -> bool:
    """Classify an exception raised during ingestion; unknown exceptions are transient."""
    if isinstance(exc, PermanentIngestionError | PermanentProviderError):
        return True
    if isinstance(exc, TransientIngestionError | TransientProviderError | OperationalError):
        return False
    if isinstance(exc, ClientError):
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
        if code in _TRANSIENT_S3_CODES or status >= 500:
            return False
        return code in _PERMANENT_S3_CODES
    return False
