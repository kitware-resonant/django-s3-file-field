from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.files.storage import default_storage
from django.urls import reverse
import pytest
import requests

from fuzzy import FUZZY_POSITIVE_INT, FUZZY_URL, Fuzzy
from s3_file_field._schemas import UploadToken
from s3_file_field._sizes import mb

if TYPE_CHECKING:
    from rest_framework.test import APIClient


@pytest.mark.parametrize(
    ("file_size", "num_parts"),
    [
        (10, 1),
        (mb(10), 2),
        (mb(12), 3),
    ],
    ids=["10B", "10MB", "12MB"],
)
def test_initiate(api_client: APIClient, file_size: int, num_parts: int) -> None:
    resp = api_client.post(
        reverse("s3_file_field:initiate"),
        {
            "field": "test_app.Resource.blob",
            "file_name": "test.txt",
            "file_size": file_size,
            "content_type": "text/plain",
        },
        format="json",
    )
    assert resp.status_code == 200
    resp_json = resp.json()
    assert resp_json == {
        "upload_token": Fuzzy(r"\A.+\Z"),
        "parts": [
            {"part_number": part_num, "size": FUZZY_POSITIVE_INT, "url": FUZZY_URL}
            for part_num in range(1, num_parts + 1)
        ],
    }


def test_initiate_content_type_invalid(api_client: APIClient) -> None:
    resp = api_client.post(
        reverse("s3_file_field:initiate"),
        {
            "field": "test_app.Resource.blob",
            "file_name": "test.txt",
            "file_size": 10,
            "content_type": "not a mime type",
        },
        format="json",
    )
    assert resp.status_code == 400
    assert [error["loc"] for error in resp.json()["detail"]] == [["content_type"]]


@pytest.mark.parametrize("file_size", [10, mb(10), mb(12)], ids=["10B", "10MB", "12MB"])
def test_full_upload_flow(
    api_client: APIClient,
    file_size: int,
) -> None:
    # Initiate the multipart upload
    resp = api_client.post(
        reverse("s3_file_field:initiate"),
        {
            "field": "test_app.Resource.blob",
            "file_name": "test.txt",
            "file_size": file_size,
            "content_type": "text/plain",
        },
        format="json",
    )
    assert resp.status_code == 200
    initiation = resp.json()
    assert isinstance(initiation, dict)
    upload_token = initiation["upload_token"]
    # The stored name is opaque to a client; read it as the server does
    stored_name = UploadToken.model_validate(upload_token).stored_name

    # Perform the upload
    completed_parts = []
    for part in initiation["parts"]:
        part_resp = requests.put(part["url"], data=b"a" * part["size"], timeout=5)
        part_resp.raise_for_status()

        completed_parts.append(
            {
                "part_number": part["part_number"],
                "etag": part_resp.headers["ETag"],
            }
        )

    # Presign the complete request
    resp = api_client.post(
        reverse("s3_file_field:complete"),
        {
            "upload_token": upload_token,
            "parts": completed_parts,
        },
        format="json",
    )
    assert resp.status_code == 200
    completion = resp.json()
    assert completion == {
        "url": Fuzzy(r".*"),
        "body": Fuzzy(r".*"),
    }
    # Complete the upload
    complete_resp = requests.post(
        completion["url"],
        data=completion["body"],
        timeout=5,
    )
    complete_resp.raise_for_status()

    # Verify the object is present in the store
    assert default_storage.exists(stored_name)

    # Finalize the upload
    resp = api_client.post(
        reverse("s3_file_field:finalize"),
        {
            "upload_token": upload_token,
        },
        format="json",
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "field_value": Fuzzy(r"\A.+\Z"),
    }

    # Verify that the Content headers were stored correctly on the object
    object_resp = requests.get(default_storage.url(stored_name), timeout=5)
    assert resp.status_code == 200
    assert object_resp.headers["Content-Type"] == "text/plain"

    default_storage.delete(stored_name)
