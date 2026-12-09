"""Read version-pinned data from the production warm S3 service."""
from contextlib import contextmanager


@contextmanager
def conditional_body(client, key, etag):
    if client.meta.endpoint_url.rstrip("/") != "https://thanos-warm-api:9000":
        raise ValueError("unexpected source endpoint")
    if not etag or etag == "*":
        raise ValueError("object version required")
    result = client.get_object(Bucket="thanos-workshop", Key=key, IfMatch=etag)
    body = result["Body"]
    try:
        if result.get("ETag") != etag:
            raise ValueError("source version changed")
        yield VersionedBody(body, etag)
    finally:
        body.close()


class VersionedBody:
    def __init__(self, body, etag):
        self.headers = {"ETag": etag}
        self.read = body.read
