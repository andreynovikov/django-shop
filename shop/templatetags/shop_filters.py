from base64 import b64encode

from django import template

register = template.Library()


@register.filter
def video_qr(product):
    """The product's video QR code as a data: URI, for an <img> that needs no request to the API"""
    return f'data:image/svg+xml;base64,{b64encode(product.video_qr_svg().encode()).decode()}'
