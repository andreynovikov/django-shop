from django import template
from django.db.models.query import QuerySet
from django.contrib.sites.models import Site


register = template.Library()


@register.simple_tag(takes_context=True)
def site_url_prefix(context):
    return '%s://%s' % (context['request'].scheme, Site.objects.get_current().domain)


@register.simple_tag
def get_class_name(ref):
    return ref.__class__.__name__


@register.filter
def exclude_qs(queryset, field):
    if isinstance(queryset, QuerySet):
        check = field.split('=', maxsplit=1)
        if len(check) > 1:
            field = check[0]
            criteria = check[1]
        else:
            criteria = True
            if field[0] == '!':
                criteria = False
                field = field[1:]
        kwargs = {field: criteria}
        return queryset.exclude(**kwargs)
    else:
        return None
