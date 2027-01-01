from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final, Self, override
from uuid import uuid4

from django.conf import settings
from django.core import checks
from django.db.models.fields.files import FileDescriptor, FileField

from ._multipart import MultipartManager, UnsupportedStorageError
from ._registry import register_field

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django import forms
    from django.core.checks import CheckMessage
    from django.core.files import File
    from django.db import models
    from typing_extensions import TypeVar

    # These generic parameters are already provided by django-stubs, but we can constrain the
    # default for "_SetT_contra" further and add an upper bound for "_GetT_co". Note that even
    # non-nullable field instances must accept None for setting, in order to clear the field.
    _SetT_contra = TypeVar("_SetT_contra", contravariant=True, default=str | File[Any] | None)
    _GetT_co = TypeVar("_GetT_co", bound=str | None, covariant=True, default=str)

    # "S3FileField" is generic at type-checking time (when used with the django-stubs Mypy plugin).
    # Declaring the field on a model and using that attribute should work fine (and provide
    # correct type information), and downstream code should rarely need to annotate a reference to
    # an S3FileField instance.
    #
    # Internally, such references are annotated "S3FileField[Any, str | None]", because:
    # * A simple "S3FileField" would not match nullable field instances, which (while rare) have a
    #   broader "_GetT_co" type of "str | None".
    # * Within the class, "self" is "S3FileField[_SetT_contra, _GetT_co]" with both unsolved.
    #   Calling "register_field(self)" requires "register_field" to accept whatever they could be
    #   solved to: only "Any" for the set type, and the bound of "_GetT_co" for the get type.
    # * The Pydantic Mypy plugin (inaccurately) types a model's constructor argument by the set
    #   type ("_SetT_contra") of the attribute, so models with an "S3FileFieldRef" attribute must
    #   have a set type of "Any" for the constructor to accept a field.
    # * Within this library, there are minimal type-checking benefits to more specificity, as the
    #   attribute set and get operations aren't currently used by any internal code.
    class _FileFieldBase(FileField[_SetT_contra, _GetT_co]): ...
else:
    _FileFieldBase = FileField

logger = logging.getLogger(__name__)

_DEFAULT_MAX_LENGTH: Final = 2000


class S3FileDescriptor(FileDescriptor):
    """Descriptor for an S3FileField's attribute on a model instance."""

    @override
    def __set__(self, instance: models.Model, value: Any) -> None:
        from .files import S3PlaceholderFile  # noqa: PLC0415

        # The behavior of the superclass "FileDescriptor.__get__" provides that when a File
        # object is assigned to the field, the content is considered uncommitted, and is saved.
        # If a string is assigned to the field, it is considered to be the value in the database,
        # and no save occurs, which is desirable here.
        # However, we want to run validators on a file-like value, not a string, hence the need
        # for S3PlaceholderFile.
        if isinstance(value, S3PlaceholderFile):
            value = value.name
        super().__set__(instance, value)


class S3FileField(_FileFieldBase):
    """
    A django model field that is similar to a file field.

    Except it supports directly uploading the file to S3 via the UI
    """

    description = (
        "A file field which is supports direct uploads to S3 via the "
        "UI and fallsback to uploaded to <randomuuid>/filename."
    )

    descriptor_class = S3FileDescriptor

    # Allow type annotations for this class to work at runtime, which is needed for Pydantic.
    # At type-checking time, this is already provided by the django-stubs Mypy plugin.
    def __class_getitem__(cls, _key: object, /) -> type[Self]:
        return cls

    def __init__(self, *args: Any, max_size: int | None = None, **kwargs: Any) -> None:
        kwargs.setdefault("max_length", _DEFAULT_MAX_LENGTH)
        kwargs.setdefault("upload_to", self.uuid_prefix_filename)
        self.max_size = max_size
        super().__init__(*args, **kwargs)

    @override
    def deconstruct(self) -> tuple[str, str, Sequence[Any], dict[str, Any]]:
        name, path, args, kwargs = super().deconstruct()
        if kwargs.get("max_length") == _DEFAULT_MAX_LENGTH:
            del kwargs["max_length"]
        if kwargs.get("upload_to") is self.uuid_prefix_filename:
            del kwargs["upload_to"]
        # "max_size" is intentionally omitted, as it has no effect on the database schema
        return name, path, args, kwargs

    @property
    def id(self) -> str:
        """Return the unique identifier for this field instance."""
        if not hasattr(self, "model"):
            # TODO: raise a more specific exception
            raise RuntimeError("contribute_to_class has not been called yet on this field.")
        return str(self)

    @property
    def configured_max_size(self) -> int | None:
        """Return the maximum file size explicitly set on this field or globally, if any."""
        if self.max_size is not None:
            return self.max_size
        setting_max_size: int | None = getattr(settings, "S3_FILE_FIELD_MAX_SIZE", None)
        return setting_max_size

    @property
    def effective_max_size(self) -> int:
        """Return the maximum file size for uploads to this field."""
        configured_max_size = self.configured_max_size
        if configured_max_size is not None:
            return configured_max_size
        return MultipartManager.from_storage(self.storage).max_upload_size

    @override
    def contribute_to_class(
        self, cls: type[models.Model], name: str, private_only: bool = False, **kwargs: Any
    ) -> None:
        # This is executed when the Field is formally added to its containing class.
        # As a side effect, self.name is set and self.__str__ becomes usable as a unique
        # identifier for the Field.
        super().contribute_to_class(cls, name, private_only=private_only, **kwargs)
        if cls.__module__ != "__fake__":
            # Django's makemigrations iteratively creates fake model instances.
            # To avoid registration collisions, don't register these.
            register_field(self)

    @staticmethod
    def uuid_prefix_filename(_instance: models.Model, filename: str) -> str:
        return f"{uuid4()}/{filename}"

    @override
    def formfield(
        self,
        *,
        form_class: type[forms.Field] | None = None,
        choices_form_class: type[forms.ChoiceField] | None = None,
        widget: forms.Widget | type[forms.Widget] | None = None,
        **kwargs: Any,
    ) -> forms.Field | None:
        """
        Return a forms.Field instance for this model field.

        This is an instance of "form_class", with a widget of "widget".
        """
        from .forms import S3FormFileField  # noqa: PLC0415

        if MultipartManager.supported_storage(self.storage):
            # Use S3FormFileField as a default, instead of forms.FileField from the superclass
            form_class = S3FormFileField if form_class is None else form_class
            # Allow the form field to reference this model field
            kwargs.setdefault("model_field", self)

            # Under django.contrib.admin.options.BaseModelAdmin, any model.FileField subclass
            # (including this field) receives a "widget" kwarg of
            # django.contrib.admin.widgets.AdminFileWidget, which renders a native file input
            # that cannot work with S3FF's upload flow. Users could suppress that with
            # formfield_overrides on each of their ModelAdmins, but this is burdensome.
            # So, instead change any AdminFileWidget to a S3FileInput here.
            if widget:
                from django.contrib.admin.widgets import AdminFileWidget  # noqa: PLC0415

                from .widgets import S3FileInput  # noqa: PLC0415

                if isinstance(widget, type):
                    if issubclass(widget, AdminFileWidget):
                        widget = S3FileInput
                elif isinstance(widget, AdminFileWidget):
                    widget = S3FileInput(attrs=widget.attrs)
        if form_class is not None:
            kwargs["form_class"] = form_class
        return super().formfield(choices_form_class=choices_form_class, widget=widget, **kwargs)

    @override
    def check(self, **kwargs: Any) -> list[CheckMessage]:
        return [
            *super().check(**kwargs),
            *self._check_supported_storage_provider(),
            *self._check_s3_signature_version(),
        ]

    def _check_supported_storage_provider(self) -> list[checks.CheckMessage]:
        if not MultipartManager.supported_storage(self.storage):
            msg = f"Incompatible storage type used with an {self.__class__.__name__}."
            logger.warning(msg)
            return [checks.Warning(msg, obj=self, id="s3_file_field.W001")]
        return []

    def _check_s3_signature_version(self) -> list[checks.CheckMessage]:
        try:
            from ._multipart_s3 import S3MultipartManager  # noqa: PLC0415
        except ImportError:
            return []
        try:
            multipart_manager = MultipartManager.from_storage(self.storage)
        except UnsupportedStorageError:
            return []
        if isinstance(multipart_manager, S3MultipartManager):  # noqa: SIM102
            if not multipart_manager.presigns_with_sigv4:
                return [
                    checks.Error(
                        "S3Storage must be configured to sign requests with "
                        "Signature Version 4 (AWS_S3_SIGNATURE_VERSION = 's3v4').",
                        obj=self,
                        id="s3_file_field.E004",
                    )
                ]
        return []
