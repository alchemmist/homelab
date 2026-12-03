"""Object storage for source, optimized, and blurred wallpaper bytes."""

import io
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol, TypedDict, override


class MediaStream(Protocol):
    """A readable object body the HTTP layer streams to a browser and then closes."""

    def read(self, size: int = 0) -> bytes:
        """Read up to size bytes of the object body."""
        ...

    def close(self) -> None:
        """Release the underlying object handle."""
        ...


NOT_FOUND_STATUS = 404
URL_EXPIRY_SECONDS = 300


class JobUrls(TypedDict):
    """The three presigned object URLs one n8n optimization job is handed."""

    sourceUrl: str
    fullPutUrl: str
    previewPutUrl: str


class Store:
    """Read and write wallpaper objects."""

    def put(self, key: str, body: bytes, content_type: str) -> None:
        """Store one object body under its key."""
        raise NotImplementedError

    def get(self, key: str) -> bytes:
        """Return one whole object body."""
        raise NotImplementedError

    def open_media(self, key: str) -> tuple[MediaStream, int]:
        """Return one object as a readable stream plus its byte length."""
        data = self.get(key)
        return io.BytesIO(data), len(data)

    def delete(self, key: str) -> None:
        """Remove one object."""
        raise NotImplementedError


class DirStore(Store):
    """Wallpaper objects stored under one local directory."""

    def __init__(self, root: Path) -> None:
        """Serve objects from the local directory ``root``."""
        self.root = root

    @override
    def put(self, key: str, body: bytes, content_type: str) -> None:
        """Write one object, creating its parent directories."""
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    @override
    def get(self, key: str) -> bytes:
        """Read one object back whole."""
        return (self.root / key).read_bytes()

    @override
    def delete(self, key: str) -> None:
        """Remove one object, tolerating a missing file."""
        path = self.root / key
        if path.exists():
            path.unlink()


class S3Store(Store):
    """RustFS via the S3 API. The cluster image installs boto3."""

    def __init__(self) -> None:
        """Point one S3 client at the RustFS endpoint."""
        import boto3
        from botocore.client import Config

        self.bucket = os.environ["WALLPAPER_BUCKET"]
        self.client = boto3.client(
            "s3",
            endpoint_url=os.environ["RUSTFS_ENDPOINT"],
            aws_access_key_id=os.environ["RUSTFS_ACCESS_KEY"],
            aws_secret_access_key=os.environ["RUSTFS_SECRET_KEY"],
            region_name=os.environ.get("RUSTFS_REGION", "us-east-1"),
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    def job_urls(self, source: str, full: str, thumb: str) -> JobUrls:
        """Presign the source read and both derivative writes of one job."""
        presigned = {
            name: self.client.generate_presigned_url(
                method,
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=URL_EXPIRY_SECONDS,
            )
            for name, method, key in (
                ("sourceUrl", "get_object", source),
                ("fullPutUrl", "put_object", full),
                ("previewPutUrl", "put_object", thumb),
            )
        }
        return JobUrls(
            sourceUrl=presigned["sourceUrl"],
            fullPutUrl=presigned["fullPutUrl"],
            previewPutUrl=presigned["previewPutUrl"],
        )

    @override
    def open_media(self, key: str) -> tuple[MediaStream, int]:
        """Stream one object straight out of the bucket."""
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        return response["Body"], int(response["ContentLength"])

    def has_webp(self, key: str) -> bool:
        """Report whether an object exists and already holds a WebP."""
        from botocore.exceptions import ClientError

        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == NOT_FOUND_STATUS:
                return False
            raise
        return (
            head["ContentLength"] > 0
            and head["ContentType"].split(";")[0] == "image/webp"
        )

    @override
    def put(self, key: str, body: bytes, content_type: str) -> None:
        """Upload one object body."""
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=body, ContentType=content_type
        )

    @override
    def get(self, key: str) -> bytes:
        """Download one object body whole."""
        """Read the driver body to EOF; bytes() pins one whole payload."""
        return bytes(self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read())
        # The driver hands back a readable body; bytes() pins it as one whole payload.

    @override
    def delete(self, key: str) -> None:
        """Delete one object."""
        self.client.delete_object(Bucket=self.bucket, Key=key)


def open_store() -> Store:
    """Return the bucket backend when RustFS is configured, else a local directory."""
    if os.environ.get("RUSTFS_ENDPOINT"):
        return S3Store()
    root = Path(os.environ.get("WALLPAPER_DIR", "/tmp/authwall"))
    return DirStore(root)


def notify_n8n(wallpaper_id: str, urls: JobUrls) -> dict[str, object]:
    """Ask n8n to optimize one upload. An empty URL means the app optimizes itself."""
    url = os.environ.get("N8N_WEBHOOK_URL", "")
    if not url:
        return {}
    token = os.environ.get("WALLPAPER_JOB_TOKEN", "")
    req = urllib.request.Request(
        url,
        data=json.dumps({"id": wallpaper_id, **urls}).encode(),
        headers={"Content-Type": "application/json", "X-Wallpaper-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            raw = response.read().decode() or "{}"
    except urllib.error.URLError as exc:
        msg = "n8n webhook failed"
        raise RuntimeError(msg) from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}
