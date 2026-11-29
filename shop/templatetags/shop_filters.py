from base64 import b64encode

from django import template
from django.template.defaultfilters import stringfilter
from django.utils.safestring import mark_safe
from django.contrib.staticfiles import finders
from django.core.files.storage import default_storage

from shop.models import ShopUserManager


register = template.Library()


@register.filter
@stringfilter
def format_phone(value):
    result = ShopUserManager.format_phone(value)
    return mark_safe(result)


@register.filter
def file_exists(filepath):
    return default_storage.exists(filepath)


@register.filter
def static_file_exists(filepath):
    return finders.find(filepath) is not None


@register.filter
def video_qr(product):
    """The product's video QR code as a data: URI, for an <img> that needs no request to the API"""
    return f'data:image/svg+xml;base64,{b64encode(product.video_qr_svg().encode()).decode()}'
