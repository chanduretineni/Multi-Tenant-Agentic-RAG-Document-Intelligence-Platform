from __future__ import annotations

import functools
from typing import Any, BinaryIO

import boto3
from botocore.config import Config

from app.config import Settings, get_settings


class S3Storage:
    """Synchronous S3 / MinIO storage client."""

    def __init__(
        self,
        bucket: str,
        endpoint_url: str | None = None,
        region: str = "us-east-1",
        access_key: str | None = None,
        secret_key: str | None = None,
    ) -> None:
        self.bucket = bucket
        config = Config(retries={"max_attempts": 3, "mode": "standard"})
        self.client: Any = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region,
            aws_access_key_id=access_key or None,
            aws_secret_access_key=secret_key or None,
            config=config,
        )

    def put_fileobj(self, key: str, fileobj: BinaryIO | Any, content_type: str) -> None:
        """Upload binary stream to S3 under specified key."""
        self.client.upload_fileobj(
            fileobj,
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )

    def get_bytes(self, key: str) -> bytes:
        """Download object content as raw bytes."""
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        return response["Body"].read()  # type: ignore[no-any-return]

    def head_bucket(self) -> None:
        """Check bucket existence and access permissions."""
        self.client.head_bucket(Bucket=self.bucket)


def build_s3_storage(settings: Settings | None = None) -> S3Storage:
    """Build S3Storage instance from settings."""
    cfg = settings or get_settings()
    return S3Storage(
        bucket=cfg.S3_BUCKET,
        endpoint_url=cfg.S3_ENDPOINT_URL or None,
        region=cfg.S3_REGION,
        access_key=cfg.S3_ACCESS_KEY or None,
        secret_key=cfg.S3_SECRET_KEY or None,
    )


@functools.lru_cache(maxsize=1)
def get_s3_storage() -> S3Storage:
    """Cached singleton S3Storage instance."""
    return build_s3_storage()
