import hashlib
import os
from collections import OrderedDict
from functools import lru_cache

from django.core.cache import cache
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import default_storage
from django.db import models

from rest_framework import serializers
from rest_framework.settings import api_settings

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field, inline_serializer


@extend_schema_field(OpenApiTypes.NUMBER)
class NumberReadOnlyField(serializers.ReadOnlyField):
    # A Decimal or int property, rendered as a JSON number. The API schema can't tell the type of a property.
    pass


@extend_schema_field(OpenApiTypes.INT)
class IntegerReadOnlyField(serializers.ReadOnlyField):
    # An int property, see NumberReadOnlyField
    pass


# Exact stock is never public: the storefronts and the integrations' feeds see at most STOREFRONT_STOCK, and the
# marketplace feeds' stock goes up to MARKETPLACE_STOCK, as the Ozon, WB and YM stock pushes do. The storefronts
# compare stock with small thresholds and dor-tak.ru's packs of 10, so STOREFRONT_STOCK must not go below 10.
STOREFRONT_STOCK = 10
MARKETPLACE_STOCK = 20


def public_stock(stock, limit=STOREFRONT_STOCK, coarse=False) -> int:
    """
    Stock as it may leave the backend: whole units, none below zero, at most the limit. Coarse stock tells only none,
    the last one or plenty (the limit): that of a set holding several of a part (Product.repeats_parts), whose count
    would tell the part's stock in steps of how many the set holds. The storefronts still tell the last one.
    """
    stock = max(0, min(limit, int(stock)))
    return limit if coarse and stock > 1 else stock


class ErrorDetailSerializer(serializers.Serializer):
    # Body of DRF exceptions in the API schema, e.g. 403 Forbidden or 404 Not Found
    detail = serializers.CharField()


def validation_error_serializer(serializer_class):
    # Body of validation errors in the API schema: messages for each invalid field,
    # and messages of validate() under non_field_errors
    names = [name for name, field in serializer_class().fields.items() if not field.read_only]
    return inline_serializer(
        name=serializer_class.__name__.removesuffix('Serializer') + 'ValidationError',
        fields={
            name: serializers.ListField(child=serializers.CharField(), required=False)
            for name in [*names, 'non_field_errors']
        },
    )


@lru_cache(maxsize=50000)
def _content_version(path, size, mtime_ns):
    # Kept by each process as well as in the shared cache: a page of products would otherwise ask the cache for
    # each image.
    key = f'media-version:{hashlib.sha256(f"{path}:{size}:{mtime_ns}".encode()).hexdigest()}'
    version = cache.get(key)
    if version is None:
        with open(path, 'rb') as content:
            version = hashlib.file_digest(content, 'sha256').hexdigest()[:16]
        cache.set(key, version, 60 * 60 * 24 * 30)  # memcached's longest relative expiry
    return version


def media_version(name, storage=default_storage):
    """
    The version of a media file for its URL, the start of its content's SHA-256, or None when the storage has no
    such file. Feed consumers and the storefronts' image caches fetch a file again only when its URL changes, while
    a name comes back for a new upload once its file is deleted, as by cleanup_product_images. A version is cached by
    the file's path, size and modification time, so only new and changed files are read.
    """
    if not name:
        return None
    try:
        path = storage.path(name)
        stat = os.stat(path)
        return _content_version(path, stat.st_size, stat.st_mtime_ns)
    except (OSError, NotImplementedError, SuspiciousFileOperation):
        return None


def versioned_url(url, name, storage=default_storage):
    """ The URL of a media file with ?v=<version>, see media_version() """
    version = media_version(name, storage)
    if not url or version is None:
        return url
    return f'{url}{"&" if "?" in url else "?"}v={version}'


class VersionedFileMixin:
    def to_representation(self, value):
        url = super().to_representation(value)
        if not url or not getattr(self, 'use_url', api_settings.UPLOADED_FILES_USE_URL):  # as FileField decides
            return url
        return versioned_url(url, value.name, value.storage)


class VersionedFileField(VersionedFileMixin, serializers.FileField):
    """ The URL of the file with ?v=<version>, see media_version() """


class VersionedImageField(VersionedFileMixin, serializers.ImageField):
    """ The URL of the image with ?v=<version>, see media_version() """


class MediaModelSerializer(serializers.ModelSerializer):
    # File URLs change with the files' content, see media_version(). A comment: the API schema shows docstrings.
    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        models.FileField: VersionedFileField,
        models.ImageField: VersionedImageField,
    }


class NonNullModelSerializer(MediaModelSerializer):
    def to_representation(self, instance):
        # The API omits empty fields. Zero and False are meaningful values for storefronts.
        def keep(value):
            return not (value is None or (isinstance(value, str) and len(value) == 0) or (hasattr(value, '__len__') and len(value) == 0))

        result = super().to_representation(instance)
        return OrderedDict([(key, result[key]) for key in result if keep(result[key])])


class DynamicFieldsModelSerializer(NonNullModelSerializer):
    def __init__(self, *args, **kwargs):
        fields = kwargs.pop('fields', None)
        super().__init__(*args, **kwargs)

        if fields is not None:
            # Drop any fields that are not specified in the `fields` argument.
            allowed = set(fields)
            existing = set(self.fields)
            for field_name in existing - allowed:
                self.fields.pop(field_name)
