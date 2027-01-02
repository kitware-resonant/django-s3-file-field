from __future__ import annotations

from typing import cast

from factories import (
    FieldValueFactory,
    MultiResourceFactory,
    OptionalResourceFactory,
    ResourceFactory,
)
from form_inspection import rendered_attrs
from fuzzy import Fuzzy
from test_app.forms import (
    DisabledResourceForm,
    MultiResourceForm,
    OptionalResourceForm,
    ResourceForm,
)
from test_app.models import MultiResource


def test_form_redisplay_create() -> None:
    """A completed upload is redisplayed when validation fails elsewhere on a create form."""
    field_value = FieldValueFactory.build(
        field_model=MultiResource, field_name="optional_blob", stored_name="key/file.txt"
    )
    field_value_str = cast("str", field_value.model_dump())
    # "blob" is missing, so the form is invalid
    form = MultiResourceForm(data={"optional_blob": field_value_str})

    assert not form.is_valid()
    # A pending upload is not yet validated, so it's named (from its stored name), but not linked
    assert rendered_attrs(form["optional_blob"]) == {
        "name": "optional_blob",
        "id": "id_optional_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.MultiResource.optional_blob",
        "value": field_value_str,
        "pending-name": "file.txt",
    }


def test_form_redisplay_create_clear() -> None:
    """An abnormal clear (with no existing file) is refused, and redisplayed as nothing."""
    form = ResourceForm(data={"blob": "s3ff:clear"})

    assert not form.is_valid()
    assert rendered_attrs(form["blob"]) == {
        "name": "blob",
        "id": "id_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.Resource.blob",
        "required": None,
        "aria-invalid": "true",
        "aria-describedby": "id_blob_error",
    }


def test_form_redisplay_create_invalid() -> None:
    """An unparseable pending value is still redisplayed, escaped and without any file info."""
    # A hostile value, to also prove that it's escaped
    invalid_value = '" onfocus="alert(1)'
    form = ResourceForm(data={"blob": invalid_value})

    assert not form.is_valid()
    # parse_html unescapes, so equality proves the value was escaped and round-tripped, rather
    # than injecting an "onfocus" attribute
    assert rendered_attrs(form["blob"]) == {
        "name": "blob",
        "id": "id_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.Resource.blob",
        "required": None,
        "value": invalid_value,
        "aria-invalid": "true",
        "aria-describedby": "id_blob_error",
    }


def test_form_redisplay_edit() -> None:
    """An untouched existing file is redisplayed when validation fails elsewhere on an edit form."""
    instance = MultiResourceFactory.build(blob="", optional_blob="key/file.txt")
    # "blob" is missing, so the form is invalid
    form = MultiResourceForm(data={}, instance=instance)

    assert not form.is_valid()
    assert rendered_attrs(form["optional_blob"]) == {
        "name": "optional_blob",
        "id": "id_optional_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.MultiResource.optional_blob",
        "existing-url": Fuzzy(r"^https?://.*/key/file\.txt"),
    }


def test_form_redisplay_edit_replace() -> None:
    """A replacement upload is redisplayed when validation fails elsewhere on an edit form."""
    instance = MultiResourceFactory.build(blob="", optional_blob="old_key/old_file.txt")
    field_value = FieldValueFactory.build(
        field_model=MultiResource, field_name="optional_blob", stored_name="key/file.txt"
    )
    field_value_str = cast("str", field_value.model_dump())
    # "blob" is missing, so the form is invalid
    form = MultiResourceForm(data={"optional_blob": field_value_str}, instance=instance)

    assert not form.is_valid()
    # The existing file's info is rendered alongside, as it's kept if the pending upload is removed
    assert rendered_attrs(form["optional_blob"]) == {
        "name": "optional_blob",
        "id": "id_optional_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.MultiResource.optional_blob",
        "value": field_value_str,
        "pending-name": "file.txt",
        "existing-url": Fuzzy(r"^https?://.*/old_key/old_file\.txt"),
    }


def test_form_redisplay_edit_clear() -> None:
    """A clear of an existing file survives when validation fails elsewhere on an edit form."""
    instance = MultiResourceFactory.build(blob="", optional_blob="key/file.txt")
    # "blob" is missing, so the form is invalid
    form = MultiResourceForm(data={"optional_blob": "s3ff:clear"}, instance=instance)

    assert not form.is_valid()
    # The cleared file's info is rendered alongside, as it's kept if the clear is undone
    assert rendered_attrs(form["optional_blob"]) == {
        "name": "optional_blob",
        "id": "id_optional_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.MultiResource.optional_blob",
        "value": "s3ff:clear",
        "existing-url": Fuzzy(r"^https?://.*/key/file\.txt"),
    }


def test_form_redisplay_edit_clear_required() -> None:
    """A refused clear of a required field's existing file is still redisplayed as cleared."""
    instance = ResourceFactory.build(blob="key/file.txt")
    form = ResourceForm(data={"blob": "s3ff:clear"}, instance=instance)

    assert not form.is_valid()
    # The user may then keep the existing file, or upload a replacement
    assert rendered_attrs(form["blob"]) == {
        "name": "blob",
        "id": "id_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.Resource.blob",
        "required": None,
        "value": "s3ff:clear",
        "existing-url": Fuzzy(r"^https?://.*/key/file\.txt"),
        "aria-invalid": "true",
        "aria-describedby": "id_blob_error",
    }


def test_form_redisplay_edit_invalid() -> None:
    """An unparseable pending value is redisplayed, unnamed, alongside the existing file's info."""
    instance = OptionalResourceFactory.build(blob="key/file.txt")
    form = OptionalResourceForm(data={"blob": "invalid:field_value"}, instance=instance)

    assert not form.is_valid()
    assert rendered_attrs(form["blob"]) == {
        "name": "blob",
        "id": "id_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.OptionalResource.blob",
        "value": "invalid:field_value",
        "existing-url": Fuzzy(r"^https?://.*/key/file\.txt"),
        "aria-invalid": "true",
        "aria-describedby": "id_blob_error",
    }


def test_form_redisplay_edit_disabled() -> None:
    """A disabled field ignores any submitted value, redisplaying the existing file."""
    instance = ResourceFactory.build(blob="key/file.txt")
    form = DisabledResourceForm(data={"blob": "invalid:field_value"}, instance=instance)

    # The submitted value is not even validated
    assert form.is_valid()
    assert rendered_attrs(form["blob"]) == {
        "name": "blob",
        "id": "id_blob",
        "base-url": "/api/s3ff_test/",
        "field-id": "test_app.Resource.blob",
        "required": None,
        "disabled": None,
        "existing-url": Fuzzy(r"^https?://.*/key/file\.txt"),
    }
