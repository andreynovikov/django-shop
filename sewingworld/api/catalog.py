from django.http import HttpResponse
from django.shortcuts import redirect

from rest_framework import viewsets, filters
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, OpenApiParameter

from shop.models import Category, ProductKind, Product, ProductSet, Stock, Basket, Order, Store
from shop.search_queries import count_query, from_page_of, suggest_queries

from sewingworld.filters import ProductFilterSet, ProductSuggestionFilterSet
from sewingworld.serializers.catalog import CategoryTreeSerializer, CategorySerializer, ProductSerializer, \
    ProductListSerializer, ProductKindSerializer, ProductImagesSerializer, ProductSuggestionSerializer, SuggestionsSerializer, \
    FoundPagesSerializer
from sewingworld.serializers.content import StoreListSerializer
from sewingworld.serializers.integrations import IntegrationProductSerializer

from .common import FilterBackend, StandardResultsSetPagination, id_params


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    lookup_value_regex = '.*'

    def get_serializer_class(self):
        if self.action == 'list':
            return CategoryTreeSerializer
        return CategorySerializer

    def get_queryset(self):
        if self.action == 'list':
            root_category = self.request.site.profile.root_category
            queryset = root_category.get_active_children()
            feed = self.request.query_params.get('feed')
            if feed is not None:
                value = feed in ('1', 'on', 't', 'true', 'y', 'yes')
                queryset = queryset.filter(feed=value)
            return queryset
        return Category.objects.filter(active=True)

    def get_object(self):
        key = self.kwargs.get(self.lookup_field)

        # An id, or the path of slugs under the site's root category, see Category.get_api_path()
        if not key.isdigit():
            root_category = self.request.site.profile.root_category
            # The slug of the last one is shared by categories elsewhere in the tree and in other sites' trees.
            # A path that names none of them stays the key, which DRF answers with 404.
            for candidate in Category.objects.filter(slug=key.split('/')[-1]):
                if candidate.get_api_path() == key and candidate.get_root() == root_category:
                    self.kwargs[self.lookup_field] = candidate.pk
                    break
        return super().get_object()


class ProductKindViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ProductKindSerializer

    def get_queryset(self):
        queryset = ProductKind.objects.all()
        products = id_params(self.request, 'product')
        if len(products) > 0:
            queryset = queryset.filter(product__in=products)
        return queryset.distinct()


class ProductOrderingFilter(filters.OrderingFilter):
    """
    Orders by any column that the products' pages publish, or by cost: the price that the site shows, its discounts
    taken off. The order of a list would tell the private columns, such as the exact stock, apart.
    """
    def get_valid_fields(self, queryset, view, context=None):
        private = set(ProductSerializer.Meta.exclude)
        return [field for field in super().get_valid_fields(queryset, view, context) if field[0] not in private]

    def filter_queryset(self, request, queryset, view):
        terms = request.query_params.get(self.ordering_param, '').split(',')
        if 'cost' in {term.strip().lstrip('-') for term in terms}:
            # an alias, which the ordering of any field takes as one of the columns
            queryset = Product.with_site_cost(queryset, request.site)
        return super().filter_queryset(request, queryset, view)


SUGGESTED_QUERIES = 5
SUGGESTED_PRODUCTS = 6
# Pages of the site that a text finds besides products, for the search box and for the list, see shop/search_pages.py
SUGGESTED_PAGES = {'categories': 3, 'places': 3, 'entries': 2}
LISTED_PAGES = {'categories': 6, 'places': 12, 'entries': 3}


class ProductViewSet(viewsets.ReadOnlyModelViewSet):
    lookup_value_regex = '[^/]+'
    queryset = Product.objects.all()
    pagination_class = StandardResultsSetPagination
    filter_backends = [FilterBackend, ProductOrderingFilter]
    filterset_class = ProductFilterSet
    filterset = None  # see FilterBackend
    ordering_fields = '__all__'

    def get_serializer_class(self):
        if self.action in ('list', 'info'):
            if self.request.query_params.get('for_xml') == 'true':
                return IntegrationProductSerializer
            return ProductListSerializer
        if self.action == 'suggestions':
            return ProductSuggestionSerializer
        if self.action == 'images':
            return ProductImagesSerializer
        return ProductSerializer

    def requested_fields(self):
        """
        The fields of the products that the list or a product's entry in it asks for, fields=id,code, or None for
        all of them. Feeds for integrations always have all of theirs.
        """
        fields = self.request.query_params.get('fields')
        if fields and self.action in ('list', 'info') and self.get_serializer_class() is ProductListSerializer:
            return fields.split(',')
        return None

    def get_serializer(self, *args, **kwargs):
        fields = self.requested_fields()
        if fields is not None:
            kwargs['fields'] = fields
        return super().get_serializer(*args, **kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action in ('list', 'suggestions'):
            queryset = queryset.filter(sites=self.request.site)
        else:  # a wholesale site tells the dealers' prices of its own products only, whatever the action
            queryset = Product.priced_for(queryset, self.request.site)
        if self.action in ('list', 'info', 'retrieve', 'bycode'):
            fields = self.requested_fields()
            if fields is not None:
                queryset = ProductListSerializer.prefetch(queryset, fields)
            elif self.get_serializer_class() is ProductSerializer:
                queryset = ProductSerializer.prefetch(queryset, self.request.site)
            else:
                queryset = self.get_serializer_class().prefetch(queryset)
        elif self.action == 'suggestions':
            queryset = ProductSuggestionSerializer.prefetch(queryset, ProductSuggestionSerializer.Meta.fields)
        return queryset

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        # Products of the same price or title come by id: without an order of their own, pages of them may repeat
        # or skip some.
        ordering = list(queryset.query.order_by) or (list(Product._meta.ordering) if queryset.query.default_ordering else [])
        if not {'pk', 'id', '-pk', '-id'} & {item for item in ordering if isinstance(item, str)}:
            queryset = queryset.order_by(*ordering, 'pk')
        return queryset

    @extend_schema(parameters=[
        OpenApiParameter('fields', str, description='Fields of the products to bring, separated by commas'),
        OpenApiParameter('ta', OpenApiTypes.INT, description='With any value, titles of the products for typeahead'),
        OpenApiParameter('for_xml', bool, description='Products as feeds of the integrations need them'),
    ])
    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        # titles for typeahead need no facets
        if self.filterset is not None and request.query_params.get('ta') is None:
            facets = self.filterset.facets()
            if facets:
                response.data['filters'] = facets
            found = self.filterset.found
            if found is not None and found.correction:
                response.data['correction'] = found.correction  # the query as it was understood
            if found is not None and found.partial:
                response.data['partial'] = True  # no product is just what the text says, these are the closest
            if found is not None and self.is_first_page():
                pages = self.filterset.pages(**LISTED_PAGES)
                if pages:
                    response.data['pages'] = FoundPagesSerializer(pages).data
                if self.is_new_search():
                    count_query(request.site, request.query_params['text'], found, response.data['count'], pages is not None)
        return response

    def is_first_page(self):
        return self.request.query_params.get('page', '1') == '1' and not self.request.query_params.get('for_xml')

    def is_new_search(self):
        """ Whether a customer has just searched: the other pages, filters and orders of what was found are the same search """
        return self.filterset.only_text and self.is_first_page() and not self.request.query_params.get('ordering') \
            and from_page_of(self.request.site, self.request.META.get('HTTP_REFERER', ''))

    @extend_schema(filters=True, responses=SuggestionsSerializer, description=(
        'What the search box offers while the customer types: popular queries, the products that the text finds, the best first, '
        'and the pages of the site that it finds'))
    @action(detail=False, filterset_class=ProductSuggestionFilterSet, filter_backends=[FilterBackend], pagination_class=None)
    def suggestions(self, request):
        products = self.filter_queryset(self.get_queryset())
        found = self.filterset.found
        if found is None:  # hardly anything is typed
            return Response({'queries': [], 'products': []})
        text = found.correction or request.query_params['text']
        suggestions = {
            'queries': suggest_queries(request.site, text, SUGGESTED_QUERIES),
            'products': self.get_serializer(products[:SUGGESTED_PRODUCTS], many=True).data,
        }
        if found.correction:
            suggestions['correction'] = found.correction
        if found.partial:
            suggestions['partial'] = True
        titles = [product['title'] for product in suggestions['products']]
        matched = []
        if pages := self.filterset.pages(**SUGGESTED_PAGES):
            suggestions['pages'] = FoundPagesSerializer(pages).data
            titles += [page['name'] for page in (*pages['categories'], *pages['entries'])]
            matched = self.filterset.stores.matched_words()
        if matched := list(dict.fromkeys([*found.matched_words(titles), *matched])):
            suggestions['matched'] = matched
        return Response(suggestions)

    @action(detail=False)
    def fields(self, request):
        return Response({f.name: f.verbose_name.capitalize() for f in Product._meta.get_fields() if hasattr(f, 'verbose_name')})

    @action(detail=True)
    def bycode(self, request, pk=None):
        product = self.get_queryset().filter(code=pk).first()
        if product is None:
            raise NotFound()
        return Response(self.get_serializer(product, context=self.get_serializer_context()).data)

    @action(detail=True)
    def info(self, request, pk=None):
        product = self.get_object()
        return Response(self.get_serializer(product, context=self.get_serializer_context()).data)

    @action(detail=True)
    def images(self, request, pk=None):
        product = self.get_object()
        return Response(self.get_serializer(product.images, context=self.get_serializer_context()).data)

    @action(detail=True, permission_classes=[IsAuthenticated])
    def price(self, request, pk=None):
        product = self.get_object()
        product_price = product.site_price(request.site)
        user = request.user
        return Response({
            'user': user.pk,
            'user_discount': user.discount,
            'price': product_price,
            'cost': Basket.product_cost_for_user(request.site, product, product_price, user)
        })

    @action(detail=True)
    def stock(self, request, pk=None):
        product = self.get_object()
        parts = list(ProductSet.objects.filter(declaration=product))
        stores = Store.objects.filter(enabled=True).select_related('city__country').order_by('city__country__ename', 'city__name')
        # what each supplier has of the product, or of each part of a set, read at once, less what reserved orders hold
        products = [item.constituent_id for item in parts] if parts else [product.pk]
        reserved = Order.reserved_quantities(products)
        stocks = {
            (stock.product_id, stock.supplier_id): stock.quantity + stock.correction - reserved.get((stock.product_id, stock.supplier_id), 0)
            for stock in Stock.objects.filter(product__in=products)
        }
        if not parts:  # stores of the suppliers that have it
            stores = stores.filter(supplier__in=[supplier for _, supplier in stocks])
        results = []
        for store in stores:
            if not parts:
                quantity = stocks[product.pk, store.supplier_id]
            else:
                # a set: as many as the scarcest part makes up, nothing when a part is missing
                quantity = 32767
                for item in parts:
                    q = stocks.get((item.constituent_id, store.supplier_id))
                    if q is None:
                        q = 0.0
                    elif item.quantity > 1:
                        q = int(q / item.quantity)
                    if q < quantity:
                        quantity = q
            if quantity > 0.0:
                results.append(store)
        return Response(StoreListSerializer(results, many=True, context=self.get_serializer_context()).data)

    @action(detail=True)
    def video(self, request, pk=None):
        product = self.get_queryset().filter(code=pk).first()
        if product is None or not product.video_url:
            raise NotFound()
        return redirect(product.video_url)

    @action(detail=True, url_path='video/qr')
    def video_qr(self, request, pk=None):
        return HttpResponse(self.get_object().video_qr_svg(), content_type='image/svg+xml')
