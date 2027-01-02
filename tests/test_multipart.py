from __future__ import annotations

from io import BytesIO
from typing import TYPE_CHECKING, cast
import urllib.parse

from botocore.exceptions import ClientError
from django.conf import settings
from django.core.files.storage import FileSystemStorage, Storage
from minio import Minio
from minio_storage.storage import MinioStorage
import pytest
import requests
from storages.backends.s3 import S3Storage

from s3_file_field._multipart import (
    CompletedPart,
    MultipartManager,
    ObjectNotFoundError,
    UploadTooLargeError,
)
from s3_file_field._multipart_minio import MinioMultipartManager
from s3_file_field._multipart_s3 import S3MultipartManager
from s3_file_field._sizes import gb, mb, tb

if TYPE_CHECKING:
    # mypy_boto3_s3 only provides types
    from collections.abc import Callable

    import mypy_boto3_s3 as s3
    from pytest_django.fixtures import Settings
    from pytest_mock import MockerFixture


def s3_storage_factory() -> S3Storage:
    storage = S3Storage(
        access_key=settings.MINIO_STORAGE_ACCESS_KEY,
        secret_key=settings.MINIO_STORAGE_SECRET_KEY,
        region_name="test-region",
        # Explicitly use the recommended production configuration for signing
        signature_version="s3v4",
        bucket_name=settings.MINIO_STORAGE_MEDIA_BUCKET_NAME,
        # For testing, connect to a local S3-compatible server
        endpoint_url=(
            f"{'https' if settings.MINIO_STORAGE_USE_HTTPS else 'http'}:"
            f"//{settings.MINIO_STORAGE_ENDPOINT}"
        ),
    )

    resource: s3.ServiceResource = storage.connection
    client: s3.Client = resource.meta.client
    try:
        client.head_bucket(Bucket=settings.MINIO_STORAGE_MEDIA_BUCKET_NAME)
    except ClientError:
        client.create_bucket(Bucket=settings.MINIO_STORAGE_MEDIA_BUCKET_NAME)

    return storage


def minio_storage_factory() -> MinioStorage:
    return MinioStorage(
        minio_client=Minio(
            endpoint=settings.MINIO_STORAGE_ENDPOINT,
            secure=settings.MINIO_STORAGE_USE_HTTPS,
            access_key=settings.MINIO_STORAGE_ACCESS_KEY,
            secret_key=settings.MINIO_STORAGE_SECRET_KEY,
            # Don't use s3_connection_params.region, let Minio set its own value internally
        ),
        bucket_name=settings.MINIO_STORAGE_MEDIA_BUCKET_NAME,
        auto_create_bucket=True,
        presign_urls=True,
        # TODO: Test the case of an alternate base_url
        # base_url='http://seaweedfs:8333/bucket-name'
    )


@pytest.fixture
def s3_storage() -> S3Storage:
    return s3_storage_factory()


@pytest.fixture
def minio_storage() -> MinioStorage:
    return minio_storage_factory()


@pytest.fixture(params=[s3_storage_factory, minio_storage_factory], ids=["s3", "minio"])
def storage(request: pytest.FixtureRequest) -> Storage:
    storage_factory = cast("Callable[[], Storage]", request.param)
    return storage_factory()


@pytest.fixture
def s3_multipart_manager(s3_storage: S3Storage) -> S3MultipartManager:
    return S3MultipartManager(s3_storage)


@pytest.fixture
def minio_multipart_manager(minio_storage: MinioStorage) -> MinioMultipartManager:
    return MinioMultipartManager(minio_storage)


@pytest.fixture
def multipart_manager(storage: Storage) -> MultipartManager:
    return MultipartManager.from_storage(storage)


def test_multipart_manager_supported_storage(storage: Storage) -> None:
    assert MultipartManager.supported_storage(storage)


def test_multipart_manager_supported_storage_unsupported() -> None:
    storage = FileSystemStorage()
    assert not MultipartManager.supported_storage(storage)


def test_multipart_manager_initiate_upload(multipart_manager: MultipartManager) -> None:
    presigned_upload = multipart_manager.initiate_upload(
        "new-object",
        100,
        "text/plain",
    )

    assert presigned_upload


def test_multipart_manager_initiate_upload_too_large(
    multipart_manager: MultipartManager,
) -> None:
    with pytest.raises(UploadTooLargeError):
        multipart_manager.initiate_upload("new-object", tb(75), "text/plain")


@pytest.mark.parametrize("file_size", [10, mb(10), mb(12)], ids=["10B", "10MB", "12MB"])
def test_multipart_manager_complete_upload(
    multipart_manager: MultipartManager, file_size: int
) -> None:
    presigned_upload = multipart_manager.initiate_upload("new-object", file_size, "text/plain")

    completed_parts = []
    for part in presigned_upload.parts:
        resp = requests.put(part.url, data=b"a" * part.size, timeout=5)
        resp.raise_for_status()
        completed_parts.append(
            CompletedPart(part_number=part.part_number, etag=resp.headers["ETag"])
        )

    presigned_completion = multipart_manager.complete_upload(
        upload_id=presigned_upload.upload_id,
        stored_name="new-object",
        parts=completed_parts,
    )
    assert presigned_completion
    assert presigned_completion.url
    assert presigned_completion.body


def test_multipart_manager_complete_upload_location(settings: Settings) -> None:
    settings.AWS_LOCATION = "test-location"
    storage = s3_storage_factory()
    multipart_manager = S3MultipartManager(storage)
    stored_name = storage.get_alternative_name("new-object", "")

    presigned_upload = multipart_manager.initiate_upload(stored_name, 10, "text/plain")
    [part] = presigned_upload.parts
    etag = requests.put(part.url, data=b"a" * 10, timeout=5).headers["ETag"]
    presigned_completion = multipart_manager.complete_upload(
        presigned_upload.upload_id, stored_name, [CompletedPart(part_number=1, etag=etag)]
    )
    requests.post(presigned_completion.url, data=presigned_completion.body, timeout=5)

    assert storage.exists(stored_name)
    assert multipart_manager.get_file_size(stored_name) == 10

    storage.delete(stored_name)


def test_multipart_manager_test_upload(multipart_manager: MultipartManager) -> None:
    multipart_manager.test_upload()


def test_multipart_manager_create_upload_id(multipart_manager: MultipartManager) -> None:
    upload_id = multipart_manager._create_upload_id("new-object", "text/plain")
    assert isinstance(upload_id, str)


def test_multipart_manager_generate_presigned_part_url(multipart_manager: MultipartManager) -> None:
    url = multipart_manager._generate_presigned_part_url("fake-upload-id", "new-object", 1, 100)

    assert isinstance(url, str)


@pytest.mark.parametrize(
    "multipart_manager_fixture",
    [
        pytest.param("s3_multipart_manager", id="s3"),
        pytest.param(
            "minio_multipart_manager",
            id="minio",
            # If this passes, declared file sizes may now be enforceable on MinIO
            marks=pytest.mark.xfail(
                strict=True,
                reason="Content-Length is not a signed header in MinIO presigned part URLs",
            ),
        ),
    ],
)
def test_multipart_manager_generate_presigned_part_url_content_length(
    request: pytest.FixtureRequest, multipart_manager_fixture: str
) -> None:
    multipart_manager: MultipartManager = request.getfixturevalue(multipart_manager_fixture)
    url = multipart_manager._generate_presigned_part_url("fake-upload-id", "new-object", 1, 100)

    # Ensure Content-Length is a signed header
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    assert "content-length" in query["X-Amz-SignedHeaders"].lower().split(";")


def test_multipart_manager_presigns_with_sigv4(s3_multipart_manager: S3MultipartManager) -> None:
    assert s3_multipart_manager.presigns_with_sigv4


# If this passes, botocore has removed this downgrading behavior
@pytest.mark.xfail(
    strict=True,
    reason="botocore downgrades presigning to SigV2 at client creation, in legacy AWS "
    "regions with no explicitly configured signature version",
)
def test_multipart_manager_presigns_with_sigv4_legacy_region() -> None:
    storage = S3Storage(
        access_key="fake-access-key",
        secret_key="fake-secret-key",
        region_name="us-east-1",
        bucket_name="fake-bucket",
    )
    assert S3MultipartManager(storage).presigns_with_sigv4


def test_multipart_manager_generate_presigned_complete_url(
    multipart_manager: MultipartManager,
) -> None:
    url = multipart_manager._generate_presigned_complete_url("fake-upload-id", "new-object")

    assert isinstance(url, str)


def test_multipart_manager_generate_presigned_complete_body(
    multipart_manager: MultipartManager,
) -> None:
    body = multipart_manager._generate_presigned_complete_body(
        [
            CompletedPart(part_number=1, etag="fake-etag-1"),
            CompletedPart(part_number=2, etag="fake-etag-2"),
        ]
    )

    assert body == (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<CompleteMultipartUpload xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        "<Part><PartNumber>1</PartNumber><ETag>fake-etag-1</ETag></Part>"
        "<Part><PartNumber>2</PartNumber><ETag>fake-etag-2</ETag></Part>"
        "</CompleteMultipartUpload>"
    )


@pytest.mark.parametrize("file_size", [10, mb(10), mb(12)], ids=["10B", "10MB", "12MB"])
def test_multipart_manager_get_file_size(
    storage: Storage, multipart_manager: MultipartManager, file_size: int
) -> None:
    stored_name = storage.get_alternative_name(f"object-with-size-{file_size}", "")
    # In theory, Storage.save can change the name, though this shouldn't happen when randomized
    stored_name = storage.save(name=stored_name, content=BytesIO(b"X" * file_size))

    size = multipart_manager.get_file_size(
        stored_name=stored_name,
    )

    assert size == file_size

    storage.delete(stored_name)


def test_multipart_manager_get_file_size_not_found(multipart_manager: MultipartManager) -> None:
    with pytest.raises(ObjectNotFoundError):
        multipart_manager.get_file_size(
            stored_name="no-such-object",
        )


@pytest.mark.parametrize(
    ("file_size", "baseline_part_size", "initial_part_size", "final_part_size", "part_count"),
    [
        # Base
        (mb(50), mb(10), mb(10), mb(10), 5),
        # Different final size
        (mb(55), mb(10), mb(10), mb(5), 6),
        # Single part
        (mb(10), mb(10), 0, mb(10), 1),
        # Too small baseline_part_size
        (mb(50), mb(2), mb(5), mb(5), 10),
        # Too large baseline_part_size
        (gb(50), gb(10), gb(5), gb(5), 10),
        # Too many parts
        (mb(100_000), mb(5), mb(10), mb(10), 10_000),
        # Maximum transferable size: exactly max_parts parts of max_part_size
        (gb(5) * 10_000, mb(64), gb(5), gb(5), 10_000),
    ],
    ids=[
        "base",
        "different_final",
        "single_part",
        "too_small_part",
        "too_large_part",
        "too_many_part",
        "max_size",
    ],
)
def test_multipart_manager_iter_part_sizes(
    mocker: MockerFixture,
    file_size: int,
    baseline_part_size: int,
    initial_part_size: int,
    final_part_size: int,
    part_count: int,
) -> None:
    mocker.patch.object(MultipartManager, "baseline_part_size", new=baseline_part_size)

    part_nums, part_sizes = zip(*MultipartManager._iter_part_sizes(file_size), strict=True)

    # TODO: zip(*) returns a tuple, but semantically this should be a list
    assert part_nums == tuple(range(1, part_count + 1))

    assert all(part_size == initial_part_size for part_size in part_sizes[:-1])
    assert part_sizes[-1] == final_part_size
