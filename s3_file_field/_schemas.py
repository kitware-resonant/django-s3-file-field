from __future__ import annotations

from typing import Annotated, Self

from django.template.defaultfilters import filesizeformat
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from ._pydantic_utils import (
    ETag,
    MimeType,
    S3FileFieldRef,
    SignedModel,
    VerbatimUrl,
)


class InitiationRequest(BaseModel, frozen=True, extra="forbid"):
    field: S3FileFieldRef  # type: ignore[misc]  # See the comment on "S3FileFieldRef"
    file_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    file_size: Annotated[int, Field(gt=0)]
    content_type: MimeType

    # This needs access to multiple fields
    @model_validator(mode="after")
    def max_file_size(self) -> Self:
        max_size = self.field.effective_max_size
        if self.file_size > max_size:
            # A custom error carries its message verbatim (a ValueError's would be prefixed with
            # "Value error, "), and a type which a client can match
            raise PydanticCustomError(
                "file_too_large",
                "File is too large; the maximum is {max_size}.",
                # The size is formatted for HTML, with a non-breaking space
                {"max_size": filesizeformat(max_size).replace("\xa0", " ")},
            )
        return self


class UploadToken(SignedModel, frozen=True, extra="forbid"):
    salt = "s3_file_field.UploadToken"

    field: S3FileFieldRef  # type: ignore[misc]  # See the comment on "S3FileFieldRef"
    upload_id: str
    object_key: str


class PresignedPart(BaseModel, frozen=True, extra="forbid"):
    part_number: Annotated[int, Field(ge=1)]
    size: Annotated[int, Field(gt=0)]
    url: VerbatimUrl


class InitiationResponse(BaseModel, frozen=True, extra="forbid"):
    upload_token: UploadToken
    parts: Annotated[list[PresignedPart], Field(min_length=1)]


class CompletedPart(BaseModel, frozen=True, extra="forbid"):
    part_number: Annotated[int, Field(ge=1)]
    # This is interpolated into the completion request's XML body, so it must never
    # admit XML metacharacters.
    etag: ETag


class CompletionRequest(BaseModel, frozen=True, extra="forbid"):
    upload_token: UploadToken
    parts: Annotated[list[CompletedPart], Field(min_length=1)]

    @field_validator("parts", mode="after")
    @classmethod
    def ordered_parts(cls, value: list[CompletedPart]) -> list[CompletedPart]:
        return sorted(value, key=lambda part: part.part_number)

    @field_validator("parts", mode="after")
    @classmethod
    def unique_parts(cls, value: list[CompletedPart]) -> list[CompletedPart]:
        part_numbers = [part.part_number for part in value]
        if len(part_numbers) != len(set(part_numbers)):
            raise ValueError("duplicate part numbers")
        return value


class CompletionResponse(BaseModel, frozen=True, extra="forbid"):
    url: VerbatimUrl
    body: str


class FieldValue(SignedModel, frozen=True, extra="forbid"):
    salt = "s3_file_field.FieldValue"

    field: S3FileFieldRef  # type: ignore[misc]  # See the comment on "S3FileFieldRef"
    # The server never mints empty object keys; an empty name would also be treated as an
    # empty value by "django.forms.FileField.to_python", changing the meaning of the value
    object_key: Annotated[str, StringConstraints(min_length=1)]
    file_size: Annotated[int, Field(gt=0)]


class FinalizationRequest(BaseModel, frozen=True, extra="forbid"):
    upload_token: UploadToken


class FinalizationResponse(BaseModel, frozen=True, extra="forbid"):
    field_value: FieldValue
