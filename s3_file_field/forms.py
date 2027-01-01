from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, override

from django.core.exceptions import ValidationError
from django.db.models.fields.files import FieldFile
from django.forms import FileField, Widget

from .files import S3PlaceholderFile
from .widgets import RedisplayValue, S3FileInput

if TYPE_CHECKING:
    from django.core.files import File
    from django.core.files.uploadedfile import UploadedFile

    from .fields import S3FileField


class S3FormFileField(FileField):
    """Form field used by render a model.S3FileField."""

    widget = S3FileInput
    default_error_messages = {
        "invalid": "Not a valid signed S3 upload.",
    }

    def __init__(self, *, model_field: S3FileField[Any, str | None], **kwargs: Any) -> None:
        self.model_field = model_field
        super().__init__(**kwargs)

    @override
    def widget_attrs(self, widget: Widget) -> dict[str, str]:
        """
        Return additional HTML attributes for the widget, derived from the model_field.

        This is called when this form field is instantiated.
        """
        attrs = super().widget_attrs(widget)
        attrs["field-id"] = self.model_field.id
        max_size = self.model_field.configured_max_size
        if max_size is not None:
            attrs["max-size"] = str(max_size)
        return attrs

    @override
    def bound_data(
        self, data: str | Literal[False] | UploadedFile[Any] | None, initial: FieldFile | None
    ) -> RedisplayValue | FieldFile | None:
        """
        Return the value to redisplay for this field when rendering a bound form.

        "data" is what "S3FileInput.value_from_datadict" extracted from the submission, and
        "initial" is the existing value: a FieldFile from a ModelForm's instance, or None.
        """
        if self.disabled:
            # A disabled field ignores submitted data when cleaning, so ignore it here too
            return initial
        if isinstance(data, str) and data:
            # A pending signed FieldValue string is redisplayed (as the widget's "value"), so
            # a completed upload survives a validation error elsewhere on the form. The existing
            # value is redisplayed alongside, as it's what the pending upload would replace, and is
            # kept if that's discarded.
            return RedisplayValue(data, initial)
        if data is False and initial:
            # A clear of an existing value is redisplayed (as the widget's clear value), so it
            # also survives a validation error elsewhere on the form. The existing value is
            # redisplayed alongside, as it's what's cleared, and is kept if that's undone. Without
            # an existing value, a clear is equivalent to a keep.
            return RedisplayValue(data, initial)
        # Otherwise (a keep), redisplay the initial value.
        return initial

    @override
    def clean(
        self,
        data: str | Literal[False] | UploadedFile[Any] | FieldFile | None,
        initial: FieldFile | None = None,
    ) -> S3PlaceholderFile | FieldFile | Literal[False] | None:
        """
        Validate the submission in light of the existing value, and return the cleaned value.

        This is called by the form, after "S3FileInput.value_from_datadict"; within it, a
        submitted value is converted and validated by "to_python".
        """
        if data is False:
            if not initial:
                # There is no existing value to clear; the widget never submits this
                raise ValidationError(self.error_messages["invalid"], code="invalid")
            if self.required:
                # The widget offers to clear a required field (as with any existing value), so
                # this must be refused explicitly; "FileField.clean" would instead demote the
                # clear to None, which then falls back to the existing value, silently keeping it
                raise ValidationError(self.error_messages["required"], code="required")
        # The superclass is untyped, but it only returns values from "to_python" or "initial"
        cleaned: S3PlaceholderFile | FieldFile | Literal[False] | None = super().clean(
            data, initial
        )
        return cleaned

    @override
    def to_python(self, data: str | File[Any] | None) -> S3PlaceholderFile | FieldFile | None:
        """
        Validate and convert a submitted FieldValue string, independently of any existing value.

        This is called during "clean", for a submitted value.
        """
        # A False (clear) value has already been consumed internally by "FileField.clean",
        # so it never reaches here
        if data in self.empty_values:
            return None
        if isinstance(data, FieldFile):
            # A FieldFile can only be this field's own initial value, cleaned in place of any
            # submitted data when this field is disabled; it never arrives from the wire.
            # It's already stored, so accept it unchanged.
            return data
        if not isinstance(data, str):
            # If this is an inline file upload, it should still be refused. We don't want to reward
            # clients for sending inline files, as it burdens the server (the very thing S3FF
            # seeks to avoid). We'd also need to implement and audit all security measures to the
            # same degree as typical S3FF uploads, which is too much complexity to support.
            raise ValidationError(self.error_messages["invalid"], code="invalid")

        placeholder_file = S3PlaceholderFile.from_field_value(data, self.model_field)
        if placeholder_file is None:
            raise ValidationError(self.error_messages["invalid"], code="invalid")

        # Check validity of the file name and size; this returns its argument unchanged
        super().to_python(placeholder_file)
        return placeholder_file
