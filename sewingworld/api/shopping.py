from django.core import signing
from django.db import transaction
from django.db.models import Prefetch

from rest_framework import mixins, viewsets, serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view, inline_serializer, OpenApiParameter, OpenApiResponse

from shop.models import Product, Basket, BasketItem, Favorites, PriceWatch

from sewingworld.serializers.common import validation_error_serializer
from sewingworld.serializers.shopping import BasketSerializer, BasketItemActionSerializer, FavoritesSerializer, \
    ComparisonSerializer, PriceWatchPeriodActionSerializer, PriceWatchProductActionSerializer, PriceWatchSerializer

from .common import FORBIDDEN, NOT_FOUND, ensure_session, id_params

# Built once, drf-spectacular expects one serializer class per component name
BASKET_ITEM_ERRORS = validation_error_serializer(BasketItemActionSerializer)
COMPARISON_ERRORS = validation_error_serializer(ComparisonSerializer)
FAVORITE_ERRORS = validation_error_serializer(FavoritesSerializer)
PRICE_WATCH_PRODUCT_ERRORS = validation_error_serializer(PriceWatchProductActionSerializer)
PRICE_WATCH_PERIOD_ERRORS = validation_error_serializer(PriceWatchPeriodActionSerializer)

BAD_BASKET_LINK = 'Ссылка недействительна'
# A product that is disabled, not on sale on the site or free, see Product.orderable(); checkout names them
PRODUCT_NOT_ORDERABLE = 'Товар снят с продажи'
# Of an account made at checkout, whose owner hasn't signed in by SMS yet: the notices are SMS to its phone
PHONE_NOT_VERIFIED = 'Подтвердите телефон: войдите на сайт с кодом из СМС'
NOT_WATCHED = 'Вы больше не следите за ценой этого товара'

BASKET_ITEM_ACTIONS = ('add_item', 'remove_item', 'update_item')
MAX_QUANTITY = 32767  # the range of BasketItem.quantity, a PositiveSmallIntegerField

SESSION_FAVORITES = 'favorites'  # an anonymous visitor's favorite product ids

PRODUCT_IDS = OpenApiResponse(response={'type': 'array', 'items': {'type': 'integer'}}, description='Product ids')


class BasketViewSet(viewsets.ModelViewSet):
    serializer_class = BasketSerializer
    queryset = Basket.objects.none()  # model for the API schema, get_queryset() needs a request

    def get_queryset(self):
        queryset = Basket.objects.filter(site=self.request.site, session_id__isnull=False, session_id=self.request.session.session_key)
        if self.action in BASKET_ITEM_ACTIONS:
            # the item actions of a basket go one at a time: its row stays locked until their transaction ends
            queryset = queryset.select_for_update()
        elif self.action in ('list', 'retrieve'):
            # the products and their prices at once, the price of each item looks them up several times
            queryset = queryset.select_related('site__profile', 'session').prefetch_related(
                Prefetch('items', queryset=BasketItem.objects.prefetch_related(Prefetch('product', queryset=Product.shown_in_items())))
            )
        return queryset

    def destroy(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    def update(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    @extend_schema(
        request=inline_serializer('BasketRestore', fields={
            'contents': serializers.CharField(help_text="From the link: '<product id>*<quantity>', separated by commas"),
        }),
        responses={204: None},
        methods=['POST']
    )
    @action(detail=False, methods=['post'])
    def restore(self, request):
        """
        Fills a basket for the session from the link in the abandoned basket notice, which the storefront's page
        at the link's path sends here. A session that has a basket keeps it. The new basket is marked secondary,
        so it gets no notice of its own. Products that can no longer be ordered on the site are left out.
        """
        data = request.data if isinstance(request.data, dict) else {}
        contents = Basket.parse_link_contents(str(data.get('contents', '')))
        products = Product.orderable(Product.objects.filter(pk__in=contents), request.site)
        if products:
            ensure_session(request)
            with transaction.atomic():
                basket, created = Basket.get_or_create_for_session(request.site, request.session.session_key)
                if created:
                    for product in products:
                        basket.items.create(product=product, quantity=product.whole_packs(contents[product.id], request.site, MAX_QUANTITY))
                    basket.secondary = True
                    basket.save()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        request=inline_serializer('BasketClear', fields={
            'sign': serializers.CharField(help_text='Signed basket id from the link'),
        }),
        responses={
            204: None,
            400: OpenApiResponse(inline_serializer('BasketClearError', fields={
                'sign': serializers.ListField(child=serializers.CharField())
            }), description='Bad signature'),
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'])
    def clear(self, request):
        """ Deletes the basket of the link in the abandoned basket notice, whichever session it is in """
        data = request.data if isinstance(request.data, dict) else {}
        try:
            basket_id = signing.Signer().unsign(str(data.get('sign', '')))
        except signing.BadSignature:
            basket_id = None
        if basket_id is None or not basket_id.isdigit():  # the default salt may sign other values elsewhere
            raise serializers.ValidationError({'sign': [BAD_BASKET_LINK]})
        Basket.objects.filter(pk=int(basket_id)).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        request=BasketItemActionSerializer,
        responses={
            204: None,
            400: BASKET_ITEM_ERRORS,
            404: NOT_FOUND,
        },
        methods=['POST']
    )
    @action(detail=True, methods=['post'], url_path='add')
    def add_item(self, request, pk=None):
        """
        Adds the quantity, 1 by default, of a product that can be ordered on the site. On a wholesale site a
        pack-only product comes in whole packs.
        """
        with transaction.atomic():
            basket = self.get_object()
            serializer = BasketItemActionSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            product = serializer.validated_data['product']
            if not Product.orderable(Product.objects.filter(pk=product.pk), request.site):
                raise ValidationError({'product': [PRODUCT_NOT_ORDERABLE]})
            quantity = serializer.validated_data.get('quantity', 1)
            item, created = basket.items.get_or_create(product=product, defaults={
                'quantity': product.whole_packs(quantity, request.site, MAX_QUANTITY)})
            if not created:
                item.quantity = product.whole_packs(item.quantity + quantity, request.site, MAX_QUANTITY)
                item.save()
            basket.save()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        request=BasketItemActionSerializer,
        responses={
            204: None,
            400: BASKET_ITEM_ERRORS,
            404: NOT_FOUND,
        },
        methods=['POST']
    )
    @action(detail=True, methods=['post'], url_path='remove')
    def remove_item(self, request, pk=None):
        with transaction.atomic():
            basket = self.get_object()
            serializer = BasketItemActionSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            basket.items.filter(product=serializer.validated_data['product']).delete()
            basket.save()
            if not basket.items.exists():
                basket.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        request=BasketItemActionSerializer,
        responses={
            204: None,
            400: BASKET_ITEM_ERRORS,
            404: NOT_FOUND,
        },
        methods=['POST']
    )
    @action(detail=True, methods=['post'], url_path='update')
    def update_item(self, request, pk=None):
        """
        Sets the quantity of a product, which 0 takes out; without one, a product not in the basket comes in once. A
        product new to the basket must be one that can be ordered on the site; one already there can still be changed,
        and checkout tells which have to go. On a wholesale site a pack-only product comes in whole packs.
        """
        with transaction.atomic():
            basket = self.get_object()
            serializer = BasketItemActionSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            product = serializer.validated_data['product']
            quantity = serializer.validated_data.get('quantity')
            if quantity is None or quantity > 0:
                item = basket.items.filter(product=product).first()
                if item is None and not Product.orderable(Product.objects.filter(pk=product.pk), request.site):
                    raise ValidationError({'product': [PRODUCT_NOT_ORDERABLE]})
                if item is None:
                    basket.items.create(product=product, quantity=product.whole_packs(quantity or 1, request.site, MAX_QUANTITY))
                elif quantity is not None:
                    item.quantity = product.whole_packs(quantity, request.site, MAX_QUANTITY)
                    item.save()
            else:
                basket.items.filter(product=product).delete()
            if not basket.items.exists():
                basket.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def session_favorites(request):
    """ The products an anonymous visitor marked as favorites, those that still exist, in the order they were marked """
    product_ids = request.session.get(SESSION_FAVORITES, [])
    existing = set(Product.objects.filter(pk__in=product_ids).values_list('id', flat=True))
    return [product_id for product_id in product_ids if product_id in existing]


@extend_schema_view(
    list=extend_schema(responses={200: FavoritesSerializer(many=True)}),
)
class FavoritesViewSet(viewsets.ModelViewSet):
    """
    The favorites of the signed-in user on the site. An anonymous visitor's are kept in the session,
    and signing in adds them to the account's, see sign_in()
    """
    serializer_class = FavoritesSerializer
    queryset = Favorites.objects.none()  # model for the API schema, get_queryset() needs a request

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Favorites.objects.none()
        return Favorites.objects.filter(site=self.request.site, user=self.request.user)

    def list(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return Response(session_favorites(request))
        return super().list(request, *args, **kwargs)

    def create(self, request):
        raise MethodNotAllowed(request.method)

    def destroy(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    def update(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    @extend_schema(
        responses={
            204: None,
            400: FAVORITE_ERRORS,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='add')
    def add_item(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = serializer.validated_data['product']
        if request.user.is_authenticated:
            Favorites.objects.get_or_create(site=request.site, user=request.user, product=product)
        else:
            product_ids = request.session.get(SESSION_FAVORITES, [])
            if product.id not in product_ids:
                request.session[SESSION_FAVORITES] = product_ids + [product.id]
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        responses={
            204: None,
            400: FAVORITE_ERRORS,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='remove')
    def remove_item(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = serializer.validated_data['product']
        if request.user.is_authenticated:
            Favorites.objects.filter(site=request.site, user=request.user, product=product).delete()
        else:
            product_ids = request.session.get(SESSION_FAVORITES, [])
            if product.id in product_ids:
                request.session[SESSION_FAVORITES] = [product_id for product_id in product_ids if product_id != product.id]
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema_view(
    list=extend_schema(responses={200: PriceWatchSerializer(many=True), 403: FORBIDDEN}),
)
class PriceWatchViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    The products whose price the signed-in user waits to drop on the site, those whose period isn't over. The user
    gets an SMS, and a mail to a confirmed address, when one does, see PriceWatch.
    """
    serializer_class = PriceWatchSerializer
    permission_classes = [IsAuthenticated]
    queryset = PriceWatch.objects.none()  # model for the API schema, get_queryset() needs a request

    def get_queryset(self):
        return PriceWatch.active().filter(site=self.request.site, user=self.request.user).prefetch_related(
            Prefetch('product', queryset=Product.shown_in_items()))

    def requested(self, serializer_class):
        serializer = serializer_class(data=self.request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    @extend_schema(
        request=PriceWatchPeriodActionSerializer,
        responses={
            204: None,
            400: PRICE_WATCH_PERIOD_ERRORS,
            403: FORBIDDEN,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='add')
    def add_item(self, request):
        """
        Watches the price of a product that can be ordered on the site for the period from now. One already watched
        keeps the price it is to beat, and its end when that is later.
        """
        data = self.requested(PriceWatchPeriodActionSerializer)
        if not request.user.phone_verified:
            raise ValidationError({'non_field_errors': [PHONE_NOT_VERIFIED]})
        products = Product.orderable(Product.objects.filter(pk=data['product'].pk), request.site)
        if not products:
            raise ValidationError({'product': [PRODUCT_NOT_ORDERABLE]})
        PriceWatch.start(request.user, request.site, products[0], data['period'])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        request=PriceWatchPeriodActionSerializer,
        responses={
            204: None,
            400: PRICE_WATCH_PERIOD_ERRORS,
            403: FORBIDDEN,
            404: NOT_FOUND,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='prolong')
    def prolong_item(self, request):
        """ Adds the period to the end of a watch """
        data = self.requested(PriceWatchPeriodActionSerializer)
        with transaction.atomic():
            watch = PriceWatch.active().select_for_update().filter(site=request.site, user=request.user, product=data['product']).first()
            if watch is None:
                raise NotFound(NOT_WATCHED)
            watch.expires += PriceWatch.PERIODS[data['period']]
            watch.save(update_fields=['expires'])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        request=PriceWatchProductActionSerializer,
        responses={
            204: None,
            400: PRICE_WATCH_PRODUCT_ERRORS,
            403: FORBIDDEN,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='remove')
    def remove_item(self, request):
        product = self.requested(PriceWatchProductActionSerializer)['product']
        PriceWatch.objects.filter(site=request.site, user=request.user, product=product).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ComparisonsViewSet(viewsets.ViewSet):
    @extend_schema(
        parameters=[OpenApiParameter('kind', OpenApiTypes.INT, description='Only products of this kind')],
        responses={
            200: PRODUCT_IDS,
        },
    )
    def list(self, request):
        comparison_list = request.session.get('comparison_list', None)
        kinds = id_params(request, 'kind')
        if comparison_list:
            product_ids = list(map(int, comparison_list.split(',')))
            if kinds:
                product_ids = list(Product.objects.filter(pk__in=product_ids, kind=kinds[-1]).values_list('id', flat=True))
        else:
            product_ids = []
        return Response(product_ids)

    @extend_schema(
        request=ComparisonSerializer,
        responses={
            200: PRODUCT_IDS,
            400: COMPARISON_ERRORS,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='add')
    def add_item(self, request):
        serializer = ComparisonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = serializer.validated_data['product']
        comparison_list = request.session.get('comparison_list', None)
        if comparison_list:
            product_ids = list(map(int, comparison_list.split(',')))
            if product.id not in product_ids:
                product_ids.append(product.id)
                request.session['comparison_list'] = ','.join(map(str, product_ids))
        else:
            request.session['comparison_list'] = str(product.id)
            product_ids = [product.id]
        return Response(product_ids)

    @extend_schema(
        request=ComparisonSerializer,
        responses={
            200: PRODUCT_IDS,
            400: COMPARISON_ERRORS,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'], url_path='remove')
    def remove_item(self, request):
        serializer = ComparisonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product_ids = []
        comparison_list = request.session.get('comparison_list', None)
        if comparison_list:
            product = serializer.validated_data['product']
            product_ids = list(filter(lambda id: id != product.id, map(int, comparison_list.split(','))))
            if product_ids:
                request.session['comparison_list'] = ','.join(map(str, product_ids))
            else:
                del request.session['comparison_list']
        return Response(product_ids)
