from django.contrib import admin

from django_tagulous.admin import TagModelAdmin

from shop.models import Tag


@admin.register(Tag)
class TagAdmin(TagModelAdmin):
    """ Tags of customers and products, with tagulous's action merging several into one """
    list_display = ['name', 'count']
    list_filter = []
    # No ordering, the model's is by name: with one, Django gives the tag fields of other admins a queryset, which
    # tagulous's form field refuses
    exclude = ['count', 'protected']
