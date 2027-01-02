# Design

django-s3-file-field moves file content directly from an HTTP client to S3, without
proxying bytes through Django. For user-facing usage, see [README.md](../README.md); this
document is an internal briefing for developers of the library itself.

## The upload protocol

An upload is three requests to this library's endpoints, interleaved with direct
transfers to S3, then a final submission to the application itself:

```mermaid
sequenceDiagram
    participant Client
    participant Django
    participant S3

    Client->>Django: POST initiate/ (file metadata)
    Django->>S3: create multipart upload
    S3-->>Django: upload_id
    Note over Django: Plan parts, presign S3 part URLs,<br/>sign an UploadToken
    Django-->>Client: UploadToken, PresignedPart[]

    loop each part
        Client->>S3: PUT file bytes to part URL
        S3-->>Client: ETag
    end

    Client->>Django: POST complete/ (UploadToken, CompletedPart[])
    Note over Django: Presign an S3 completion request
    Django-->>Client: presigned completion request

    Client->>S3: POST completion request
    Note over S3: Object now exists

    Client->>Django: POST finalize/ (UploadToken)
    Django->>S3: HEAD object
    S3-->>Django: size
    Note over Django: Sign a FieldValue
    Django-->>Client: FieldValue

    Client->>Django: Django form / REST API submission,<br/>with FieldValue in place of file bytes
    Note over Django: Verify signature,<br/>attach the stored name to the model field
```

`initiate` and `complete` bound the S3 multipart upload lifecycle (they presign S3's own
operations). `finalize` and the `FieldValue` submission relate the otherwise-orphaned S3
object back to a model in the database.

| Stage | Endpoint | Request → Response |
|---|---|---|
| `initiate` | `POST initiate/` | `InitiationRequest` → `InitiationResponse` |
| `complete` | `POST complete/` | `CompletionRequest` → `CompletionResponse` |
| `finalize` | `POST finalize/` | `FinalizationRequest` → `FinalizationResponse` |
| usage | any Django form / DRF endpoint | `FieldValue` → saved model instance |

## Design principles

- **Django never touches file bytes.** The server only issues presigned URLs and verifies
  outcomes; all content flows client → S3. Even `CompleteMultipartUpload` is presigned by
  the server and executed by the client. Inline file submissions are refused by both the
  form field and the DRF serializer field.
- **An upload targets a specific `S3FileField` instance.** The initiation request
  identifies it by a stringified reference; that `S3FileField`'s options determine both
  the generated stored name and the Django `Storage` used for every S3 interaction.
- **The server is stateless.** No database rows track in-flight uploads. All upload
  state (`field`, `upload_id`, `stored_name`) travels in the `UploadToken`: a signed,
  timestamped, opaque string the client must return at subsequent stages. The final
  `field_value` is likewise a signed claim (`FieldValue`: `field`, `stored_name`,
  `file_size`), so any later Django form or DRF serializer submission is verifiable
  without shared state.
- **The client is untrusted.** Every inbound payload is validated by a Pydantic model
  (`_schemas.py`); anything echoed back by the client is either signed (tokens) or
  strictly constrained (e.g. ETags, which are interpolated into the completion XML body).
- **`finalize` verifies, not trusts.** The `field_value` is only minted after a `HEAD`
  confirms the object actually exists in storage, with its size read from storage rather
  than from the client.
- **`FieldValue` stands in where the file would be.** A Django form or DRF serializer
  receives the signed `FieldValue` string as the submitted value for the file field, in
  place of file content. The Django form `S3FileInput` widget or DRF serializer
  `S3FileSerializerField` field verifies it (both the signature and that it is bound to
  that same `S3FileField`, so a `FieldValue` cannot be replayed against a different
  field) and substitutes a placeholder file (`S3PlaceholderFile`), which is saved by
  Django as a simple string reference (the stored name), without needing to access S3.
  The submitted value has three forms, which the form widget and serializer field both
  translate to Django's conventions, so clients see only the opaque `FieldValue`:
  - a `FieldValue` string sets the file;
  - an empty string, or an omitted field, leaves the file unchanged (the element's
    `value` is empty when there is nothing to submit, and the element omits itself from
    its form's data, so both arise naturally);
  - `CLEAR_VALUE` (`"s3ff:clear"`, what the element submits to clear) or JSON `null`
    (DRF's convention, usable by a REST client) clears the file.

  In the other direction, a DRF serializer represents the field as the stored file's URL
  (or `null`), as DRF's `FileField` does. The clients don't yet offer a clear operation,
  so a REST client clears a file by submitting `null` itself.
- **Storage backends are pluggable.** `MultipartManager` is the S3-layer facade;
  `S3MultipartManager` (`django-storages`) and `MinioMultipartManager`
  (`django-minio-storage`) implement the storage-specific presigning. It is selected at
  request time from the field's Django `Storage`.
- **A file is addressed by its stored name, as Django does.** The `stored_name` is what
  Django calls a file's `name`: what a `Storage` accepts and what the model field stores.
  The key of the object in the bucket can differ (`S3Storage` prefixes its `location`).
  Tokens, views, and the public methods of `MultipartManager` carry only stored names.
  Each backend maps a stored name to its object key in one place, exactly as its
  `Storage` does, so an upload is stored where the `Storage` will look for it.
