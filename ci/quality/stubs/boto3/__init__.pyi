# Typed stub of the pinned boto3 entry point; the botocore package comment explains why
# these stubs exist. The gallery builds one S3-compatible client from it, so only that
# construction call is declared, with the exact keyword set the image configures.

from typing import Literal

from botocore import Config as Config
from botocore.client import Client as Client


def client(
    service_name: Literal["s3"],
    *,
    endpoint_url: str,
    aws_access_key_id: str,
    aws_secret_access_key: str,
    region_name: str,
    config: Config,
) -> Client:
    """Build one S3-compatible client pointed at the configured endpoint."""
    ...
