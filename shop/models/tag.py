from collections import Counter

from django.db import transaction
from django.db.models import Count

from django_tagulous.models import TagModel

__all__ = [
    'Tag'
]


class Tag(TagModel):
    """
    Marketing tags of customers and products, one set for both: an accepted order gives the customer the tags of its
    products (Order.append_product_tags), and staff tag the customers of selected orders. Tags are separated by commas
    only, so a tag can have several words, and match regardless of case.
    """
    class TagMeta:
        space_delimiter = False
        # Removed only by staff: a tag left unused stays in the autocomplete, and a hot backup's users never point at
        # a tag the full backup lacks
        protect_all = True

    class Meta(TagModel.Meta):
        verbose_name = 'тег'
        verbose_name_plural = 'теги'

    @classmethod
    def named(cls, names):
        """ The tags of these names, regardless of case, created if missing """
        tags = []
        for name in names:
            tag = cls.objects.filter(name__iexact=name).first()
            tags.append(tag or cls.objects.create(name=name))
        return tags

    @classmethod
    def recount(cls, ids):
        """ Counts the customers and products of these tags again, after their many-to-many rows changed in bulk """
        counts = Counter()
        for field in ('users', 'products'):
            counts.update(dict(cls.objects.filter(pk__in=ids).annotate(n=Count(field)).values_list('pk', 'n')))
        tags = [cls(pk=pk, count=counts[pk]) for pk in ids]
        cls.objects.bulk_update(tags, ['count'], batch_size=1000)

    @transaction.atomic
    def merge_tags(self, tags):
        """
        Moves the customers and products of the tags to this one and deletes them, for the admin's merge action.
        Tagulous's own merge goes object by object, and leaves the tags, as unused ones aren't deleted (protect_all).
        """
        merged = list(self._prep_merge_tags(tags).values_list('pk', flat=True))
        if not merged:
            return
        for related in self.get_related_fields():
            field = related.field
            through = field.remote_field.through
            tagged, tag = f'{field.m2m_field_name()}_id', f'{field.m2m_reverse_field_name()}_id'
            rows = through.objects.filter(**{f'{tag}__in': merged})
            ids = set(rows.values_list(tagged, flat=True))
            rows.delete()
            ids -= set(through.objects.filter(**{tag: self.pk}).values_list(tagged, flat=True))
            through.objects.bulk_create([through(**{tagged: pk, tag: self.pk}) for pk in ids], batch_size=5000)
        type(self).objects.filter(pk__in=merged).delete()
        self.recount([self.pk])
        self.refresh_from_db(fields=['count'])
