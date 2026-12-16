import re
import barcode as bc

from django import template
from django.utils.safestring import mark_safe

from shop import health
from shop.models import ImportRun


register = template.Library()


@register.simple_tag
def barcode(number, fmt='code128', width=0.5, height=15):
    """
    Render a number as an SVG barcode.
    """
    if fmt == 'ean13':
        number = '{:012d}'.format(number)
    CODE = bc.get_barcode_class(fmt)
    code = CODE(str(number)).render(writer_options={'module_width': width, 'module_height': height, 'compress': True}).decode()
    code = re.sub(r'^.*(?=<svg)', '', code)
    return mark_safe(code)


@register.simple_tag
def import_status():
    """ The 1C import's state for the admin's top bar, see ImportRun.status() """
    return ImportRun.status()


@register.simple_tag(takes_context=True)
def health_status(context):
    """
    The indicators of the admin's top bar by group, with their names, see health.summary(); None for those who may
    not see them
    """
    request = context.get('request')
    user = getattr(request, 'user', None)
    if user is None or not user.has_perm('shop.view_healthcheck'):
        return None
    return [{'group': group, 'name': name, **health.summary(group)} for group, name in health.GROUPS.items()]
