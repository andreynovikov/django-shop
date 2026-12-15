import datetime

from django.conf import settings
from django.db.models import Count
from django.http import Http404
from django.utils import timezone

from rest_framework import views, viewsets
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from drf_spectacular.utils import extend_schema

from .models import Entry, Category
from .serializers import EntrySerializer, EntryListSerializer, TagCloudSerializer, CategorySerializer


class StandardResultsSetPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100

    def get_paginated_response(self, data):
        return Response({
            'next': self.get_next_link(),
            'previous': self.get_previous_link(),
            'count': self.page.paginator.count,
            'totalPages': self.page.paginator.num_pages,
            'currentPage': self.page.number,
            'pageSize': self.get_page_size(self.request),
            'results': data
        })


class EntryViewSet(viewsets.ReadOnlyModelViewSet):
    lookup_value_regex = '.*'
    pagination_class = StandardResultsSetPagination
    filtering_fields = [f.name for f in Entry._meta.get_fields()]

    def get_serializer_class(self):
        if self.action == 'list':
            return EntryListSerializer
        return EntrySerializer

    def get_queryset(self):
        queryset = Entry.objects.filter(sites=self.request.site, status=Entry.PUBLISHED) \
            .select_related('author').prefetch_related('categories', 'related', 'tags')

        for field, values in self.request.query_params.lists():
            base_field = field.split('__', 1)[0]
            if base_field not in self.filtering_fields:
                continue

            if field == 'tags':
                # an entry with several of the tags is listed once
                queryset = queryset.filter(pk__in=Entry.objects.filter(tags__name__in=values).values('pk'))
            elif field == 'categories':
                # ids only: any other value finds no entries, as an unknown category does
                ids = [int(value) for value in values if value.isascii() and value.isdigit()]
                queryset = queryset.filter(pk__in=Entry.objects.filter(categories__in=ids).values('pk'))

        return queryset

    def get_object(self):
        """
        Retrieves an entry by its short link (the base36 pk of Entry.short_url) or by its full link,
        year/month/day/slug. A key of digits is a short link too, never a pk: "12" is entry 38. Any other key finds none.
        """
        key = self.kwargs.get(self.lookup_field)
        if key.isascii() and key.isalnum():  # short link
            self.kwargs[self.lookup_field] = int(key, 36)
            return super().get_object()
        else:
            try:
                year, month, day, slug = key.split('/')
                date = datetime.datetime.strptime('{}__{}__{}'.format(year, month, day), '%Y__%m__%d').date()
                since = self._make_date_lookup_arg(date)
                until = self._make_date_lookup_arg(date + datetime.timedelta(days=1))
                lookup_kwargs = {
                    "publication_date__gte": since,
                    "publication_date__lt": until,
                    "slug": slug
                }
                obj = self.get_queryset().filter(**lookup_kwargs).first()
            except (ValueError, OverflowError):  # not four parts, no date, or the last day of the calendar
                raise Http404
            if obj is None:
                raise Http404
            return obj

    def _make_date_lookup_arg(self, value):
        value = datetime.datetime.combine(value, datetime.time.min)
        if settings.USE_TZ:
            value = timezone.make_aware(value)
        return value


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    lookup_value_regex = '.*'

    def get_serializer_class(self):
        return CategorySerializer

    def get_queryset(self):
        return Category.objects.filter(entries__sites=self.request.site, entries__status=Entry.PUBLISHED).annotate(count=Count('entries'))

    def get_object(self):
        key = self.kwargs.get(self.lookup_field)
        if not key.isdigit():
            instance = self.get_queryset().filter(slug=key).first()
            if instance is not None:
                self.kwargs[self.lookup_field] = instance.pk
        return super().get_object()


class TagView(views.APIView):
    @extend_schema(responses=TagCloudSerializer(many=True))
    def get(self, request, *args, **kwargs):
        entries = Entry.objects.filter(sites=self.request.site, status=Entry.PUBLISHED)
        tags = Entry.tags.tag_model.objects.filter(
            entry__in=entries
        ).distinct().weight()
        serializer = TagCloudSerializer(tags, many=True)
        return Response(serializer.data)
