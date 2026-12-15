import base64
import logging
import mimetypes
import re

from decimal import Decimal, ROUND_UP

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.mail import mail_admins
from django.db import transaction
from django.db.models import Prefetch
from django.template.loader import render_to_string

from rest_framework import views, viewsets, serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import StaticHTMLRenderer
from rest_framework.response import Response

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view, inline_serializer, OpenApiParameter, OpenApiResponse, \
    PolymorphicProxySerializer

from integrations.yookassa.tasks import find_receipt
from integrations.yookassa.payments import PaymentFailed, PaymentRefused, awaiting_payment, create_payment, payable, return_url

from constance import config

from shop import order_lock
from shop.models import Basket, Contractor, Order, OrderItem, PosTerminal, Product, ShopUser, Serial, Stock
from shop.tasks import metrika
from shop.tasks.user_interaction import notify_user_order_new_sms, notify_user_order_new_mail
from shop.tasks.workflow import RESERVATION_EXPIRED_ALERT, update_order, without_alert, write_order

from sewingworld.serializers.common import ErrorDetailSerializer, validation_error_serializer
from sewingworld.serializers.orders import OrderListSerializer, OrderSerializer, OrderActionSerializer, \
    OrderFullSerializer, PreorderSerializer, ReservableSerializer, ReservationCloseSerializer, ReserveAvailabilitySerializer, \
    ReserveSerializer, SerialSerializer, StoreReservationsSerializer

from sewingworld.throttles import UserUpdateIpThrottle

from .common import FORBIDDEN, NOT_FOUND, READ_ORDERS, STORE_ASSISTANT, THROTTLED, StandardResultsSetPagination, \
    assisted_stores, holds_api_permission, id_params, reads_all
from .shopping import MAX_QUANTITY, PRODUCT_NOT_ORDERABLE
from .users import queue_email_confirmation

logger = logging.getLogger("django")

# Built once, drf-spectacular expects one serializer class per component name
ORDER_ERRORS = validation_error_serializer(OrderActionSerializer)
PREORDER_ERRORS = validation_error_serializer(PreorderSerializer)
RESERVE_ERRORS = validation_error_serializer(ReserveSerializer)
RESERVABLE_ERRORS = validation_error_serializer(ReservableSerializer)

# What the storefronts show the buyer when an order or a payment fails
BASKET_GONE = 'Корзина пуста или заказ по ней уже оформлен'
BASKET_EMPTY = 'Корзина пуста'
ORDER_FAILED = 'Не удалось оформить заказ, попробуйте ещё раз через несколько минут'
# What the buyer is told when the basket holds products that can't be ordered, with their titles
NOT_ORDERABLE_ONE = 'Товар снят с продажи, удалите его из корзины: {}'
NOT_ORDERABLE_MANY = 'Товары сняты с продажи, удалите их из корзины: {}'
# ... and when it holds parts of packs, with their titles and packs
NOT_WHOLE_PACKS_ONE = 'Товар продаётся только целыми упаковками, исправьте количество: {}'
NOT_WHOLE_PACKS_MANY = 'Товары продаются только целыми упаковками, исправьте количество: {}'
# What the buyer is told who changes an order that managers have taken up
ORDER_IN_WORK = 'Заказ уже в работе, изменить его может только менеджер'
PAYMENT_FAILED = 'Не удалось перейти к оплате, попробуйте ещё раз через несколько минут'
# What a store assistant is told when closing a reservation fails, see OrderViewSet.reservation()
RESERVATION_CLOSED = 'Резерв уже снят'
RESERVATION_OUTCOME = 'Укажите, выдан резерв или отменён'
# How a store assistant closes a reservation: the order's status and the line added to the manager's comment
RESERVATION_OUTCOMES = {
    'done': (Order.STATUS_DONE, 'Резерв выдан покупателю в магазине'),
    'canceled': (Order.STATUS_CANCELED, 'Резерв отменён в магазине'),
}
# The buyer's own orders, or any order whole for the holder of the api_read_orders permission
ORDER_LIST_ITEM = 'OrderListItem'
ORDER_LIST = PolymorphicProxySerializer(
    component_name=ORDER_LIST_ITEM,
    serializers=[OrderListSerializer, OrderFullSerializer],
    resource_type_field_name=None,
    many=True,
)


def order_list_any_of(result, generator, request, public):
    """
    Schema postprocessing hook, see SPECTACULAR_SETTINGS: a list item is anyOf the two, as an OrderFull has every field
    of an OrderList and would fail oneOf, which takes exactly one
    """
    item = result.get('components', {}).get('schemas', {}).get(ORDER_LIST_ITEM)
    if item and 'oneOf' in item:
        item['anyOf'] = item.pop('oneOf')
    return result


def available_to_reserve(product, stocks):
    """
    What the product's stock rows leave to reserve, {supplier id: quantity}: each supplier's stock less what its open
    reservations hold, see OrderViewSet.reserve()
    """
    stocks = list(stocks)
    reserved = Order.reserved_quantities([product.pk], [stock.supplier_id for stock in stocks]) if stocks else {}
    return {stock.supplier_id: stock.quantity + stock.correction - reserved.get((product.pk, stock.supplier_id), 0) for stock in stocks}


ORDER = PolymorphicProxySerializer(
    component_name='OrderDetail',
    serializers=[OrderSerializer, OrderFullSerializer],
    resource_type_field_name=None,
)


def data_uri(file, name):
    """ The file's content as a data: URI, by the type of its name """
    content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    return f'data:{content_type};base64,{base64.b64encode(file.read()).decode()}'


def static_data_uri(path):
    with open(finders.find(path), 'rb') as file:
        return data_uri(file, path)


def field_data_uri(field_file, default):
    """ An image field's file as a data: URI, or the static default when it is empty or missing """
    if field_file:
        try:
            with field_file.open('rb') as file:
                return data_uri(file, field_file.name)
        except OSError:
            logger.warning('Missing file %s', field_file.name)
    return static_data_uri(default)


def bill_images(seller):
    """
    The images of the bill (shop/order/bill.html) inside it: the API host serves no static files, and the storefront
    opens the bill through its proxy
    """
    return {
        'logo': static_data_uri('i/logo.svg'),
        'stamp': field_data_uri(getattr(seller, 'stamp', None), 'i/stamp.jpg'),
        'script': field_data_uri(getattr(seller, 'script', None), 'i/script-dir.jpg'),
    }


def checkout_refusal(basket, site):
    """
    Why the basket can't be ordered on the site, or None: products that can no longer be ordered there
    (Product.orderable()), or, on a wholesale site, parts of packs (Product.whole_packs()), which an item holds from
    before its product was sold in packs or its pack grew
    """
    items = list(basket.items.select_related('product'))
    orderable = {product.pk for product in Product.orderable(Product.objects.filter(pk__in=[item.product_id for item in items]), site)}
    refused = [f'«{item.product.title}»' for item in items if item.product_id not in orderable]
    if refused:
        return (NOT_ORDERABLE_ONE if len(refused) == 1 else NOT_ORDERABLE_MANY).format(', '.join(refused))
    parts = [f'«{item.product.title}», в упаковке {max(1, item.product.pack_factor)} шт.' for item in items
             if item.quantity != item.product.whole_packs(item.quantity, site, MAX_QUANTITY)]
    if parts:
        return (NOT_WHOLE_PACKS_ONE if len(parts) == 1 else NOT_WHOLE_PACKS_MANY).format('; '.join(parts))
    return None


def order_id(pk):
    """ The order id in the URL, or 404: int() takes other digits too, such as '²', and fails on some """
    if not re.fullmatch(r'[0-9]{1,18}', str(pk)):
        raise NotFound()
    return int(pk)


def notify_new_order(order_id):
    # Give the buyer five minutes to fill out the order details.
    try:
        notify_user_order_new_mail.apply_async((order_id,), countdown=300)
        notify_user_order_new_sms.apply_async((order_id,), countdown=300)
    except Exception as error:
        mail_admins('Task error', f'Failed to send notification: {error}', fail_silently=True)


def adopt_order_email(request, view, order):
    """
    A buyer without an address gets the one typed for the order, to confirm: order mail goes only to
    the buyer's confirmed address, and is postponed until then.
    """
    user = order.user
    if not order.email or user.email or ShopUser.objects.filter(email__iexact=order.email).exclude(pk=user.pk).exists():
        return
    user.email = order.email
    user.email_verified = False
    user.save(update_fields=['email', 'email_verified'])
    queue_email_confirmation(request, view, user)


def shown(orders):
    """ The orders with what OrderSerializer shows: the totals and prices of items look up the site profile and the prices of the products """
    return orders.select_related('site__profile', 'store__city__country', 'seller', 'courier__pos_terminal').prefetch_related(
        Prefetch('items', queryset=OrderItem.objects.prefetch_related(Prefetch('product', queryset=Product.shown_in_items()))),
        'seller__posterminal_set'
    )


@extend_schema_view(
    list=extend_schema(
        description='The caller\'s orders. The holder of the api_read_orders permission gets every order, whole '
                    '(OrderFull); being a superuser is not enough.',
        parameters=[
            OpenApiParameter('filter', str, enum=['active', 'done', 'canceled'], description='Only active, done or canceled orders'),
            OpenApiParameter('site', OpenApiTypes.INT, description='Only orders made on this site'),
        ],
        responses={200: ORDER_LIST, 403: FORBIDDEN}
    ),
    retrieve=extend_schema(
        description='An order of the caller\'s, or any order, whole (OrderFull), for the holder of the api_read_orders permission.',
        responses={200: ORDER, 403: FORBIDDEN, 404: NOT_FOUND}
    ),
    update=extend_schema(responses={
        200: OrderSerializer, 400: ORDER_ERRORS, 403: FORBIDDEN, 404: NOT_FOUND,
        409: OpenApiResponse(ErrorDetailSerializer, description='The order is no longer new: only managers change it'),
        429: THROTTLED,
    }),
    partial_update=extend_schema(responses={
        200: OrderSerializer, 400: ORDER_ERRORS, 403: FORBIDDEN, 404: NOT_FOUND,
        409: OpenApiResponse(ErrorDetailSerializer, description='The order is no longer new: only managers change it'),
        429: THROTTLED,
    }),
)
class OrderViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]
    queryset = Order.objects.none()  # model for the API schema, get_queryset() needs a request
    pagination_class = StandardResultsSetPagination

    def reads_all(self):
        """ Every order is read, by the holder of api_read_orders; anything else is done to the caller's own orders """
        return self.action in ('list', 'retrieve') and reads_all(self.request, READ_ORDERS)

    def get_throttles(self):
        if self.action in ('update', 'partial_update'):
            # An email typed for the order becomes the buyer's unless another account has it, see adopt_order_email,
            # so changes tell which addresses are taken, as changes of the profile do, and share their limit
            return [UserUpdateIpThrottle()]
        return super().get_throttles()

    def get_serializer_class(self):
        if self.reads_all():
            return OrderFullSerializer
        elif self.action == 'list':
            return OrderListSerializer
        elif self.action == 'retrieve':
            return OrderSerializer
        else:
            return OrderActionSerializer

    def get_queryset(self):
        filters = {} if self.reads_all() else {'user': self.request.user}
        excludes = {}
        order_sites = id_params(self.request, 'site')
        if order_sites:
            filters['site'] = order_sites[-1]
        order_filter = self.request.query_params.get('filter', None)
        if order_filter == 'done':
            filters['status__in'] = [Order.STATUS_DONE, Order.STATUS_FINISHED]
        elif order_filter == 'canceled':
            filters['status'] = Order.STATUS_CANCELED
        elif order_filter == 'active':
            excludes['status__in'] = [Order.STATUS_DONE, Order.STATUS_FINISHED, Order.STATUS_CANCELED]
        queryset = Order.objects.order_by('-id').filter(**filters).exclude(**excludes)
        # the totals and prices of items look up the order's site profile, and the prices of the products
        if self.reads_all():  # the full order has ids of related objects
            queryset = queryset.select_related('site__profile').prefetch_related('items')
        elif self.action == 'list':  # the receipt link looks up the terminals, see PosTerminal.order_receipt_url()
            queryset = queryset.select_related('site__profile', 'seller', 'courier__pos_terminal').prefetch_related(
                'items', 'seller__posterminal_set')
        elif self.action == 'retrieve':
            queryset = shown(queryset)
        return queryset

    @extend_schema(
        request=None,
        parameters=[OpenApiParameter(
            'Idempotency-Key', str, location=OpenApiParameter.HEADER, pattern=r'^[1-9][0-9]{0,18}$',
            description='Basket ID. Retrying with the same ID returns the same order for this user and storefront.',
        )],
        responses={
            200: OrderSerializer,
            400: OpenApiResponse(ErrorDetailSerializer, description='Invalid idempotency key, no basket, an empty basket, products '
                                                                    'that can no longer be ordered or parts of packs, or failed to '
                                                                    'register the order'),
            403: FORBIDDEN,
            500: OpenApiResponse(ErrorDetailSerializer, description='Failed to register the order. Retry with the same key.'),
        },
    )
    def create(self, request):
        # The storefront sends the basket id as Idempotency-Key and retries once after a network error or a 5xx.
        # The order keeps '<site>:<basket>' in basket_checkout_key (unique), so a retry after the basket has been
        # ordered and deleted gets that order back. A failure with a key answers 500, so that it is retried.
        key = request.headers.get('Idempotency-Key')
        if key is not None and not re.fullmatch(r'[1-9][0-9]{0,18}', key):
            return Response({'detail': 'Invalid idempotency key'}, status=status.HTTP_400_BAD_REQUEST)

        session_key = request.session.session_key
        if not session_key:  # without it, the query would match every basket left without a session
            return Response({'detail': BASKET_GONE}, status=status.HTTP_400_BAD_REQUEST)
        baskets = Basket.objects.filter(site=request.site, session_id=session_key)
        if key is not None:
            baskets = baskets.filter(pk=key)

        try:
            with transaction.atomic():
                try:
                    basket = baskets.select_for_update().get()
                except Basket.DoesNotExist:
                    # A concurrent checkout holds the basket lock until the order and deletion commit.
                    if key is not None:
                        order = Order.objects.filter(user=request.user, basket_checkout_key=f'{request.site.pk}:{key}').first()
                        if order is not None:
                            return Response(OrderSerializer(order, context=self.get_serializer_context()).data)
                    return Response({'detail': BASKET_GONE}, status=status.HTTP_400_BAD_REQUEST)

                if basket.quantity == 0:
                    return Response({'detail': BASKET_EMPTY}, status=status.HTTP_400_BAD_REQUEST)
                refusal = checkout_refusal(basket, request.site)
                if refusal:
                    return Response({'detail': refusal}, status=status.HTTP_400_BAD_REQUEST)

                # Keep the storefront site in the key because an integration can override the order's site.
                order = Order.register(basket, site=request.site, basket_checkout_key=f'{request.site.pk}:{basket.pk}',
                                       **metrika.checkout_fields(request.site, request.COOKIES))
                basket.delete()
                transaction.on_commit(lambda: notify_new_order(order.id), robust=True)
        except Exception:
            # mail_admins('Order error', 'Failed to register order: %s' % e, fail_silently=True)
            logger.exception('Failed to register order')
            error_status = status.HTTP_400_BAD_REQUEST if key is None else status.HTTP_500_INTERNAL_SERVER_ERROR
            return Response({'detail': ORDER_FAILED}, status=error_status)

        request.session.pop('discount', None)  # clear promo discount
        # The items reset the stock of their products: it is counted for all of them at once, not one by one
        Product.count_reset_stocks(Product.objects.filter(pk__in=order.items.values('product')))
        order = shown(Order.objects.filter(pk=order.pk)).get()
        return Response(OrderSerializer(order, context=self.get_serializer_context()).data)

    def update(self, request, *args, **kwargs):
        """
        The buyer's name, email, address and comment for a new order of theirs. Once managers take it up, only they
        change it. The change goes into the order's history, and a manager's page holding the order loses it.
        """
        serializer = OrderActionSerializer(data=request.data, partial=kwargs.get('partial', False))
        serializer.is_valid(raise_exception=True)
        pk = order_id(kwargs.get(self.lookup_field))
        with transaction.atomic():
            order = order_lock.locked_order(pk, user=request.user)  # another's order stays unlocked
            if order is None:
                raise NotFound()
            if order.status != Order.STATUS_NEW:
                return Response({'detail': ORDER_IN_WORK}, status=status.HTTP_409_CONFLICT)
            write_order(order, serializer.validated_data, {}, request.user, 'покупателем')
        adopt_order_email(request, self, order)
        return Response(OrderSerializer(order, context=self.get_serializer_context()).data)

    def destroy(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    @extend_schema(
        request=PreorderSerializer,
        responses={
            200: OrderSerializer,
            400: PREORDER_ERRORS,
            403: FORBIDDEN,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'])
    def preorder(self, request):
        """
        A request to be told when a product that can be ordered on the site arrives: an order of one item, registered
        from a basket of its own, which goes with it or, on failure, with all the rest
        """
        serializer = PreorderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = serializer.validated_data['product']
        if not Product.orderable(Product.objects.filter(pk=product.pk), request.site):
            raise ValidationError({'product': [PRODUCT_NOT_ORDERABLE]})
        # the session row is saved outside the transaction: its middleware updates it after the response
        request.session.save()
        request.session.modified = True
        with transaction.atomic():
            basket = Basket.objects.create(site=request.site, session_id=request.session.session_key, secondary=True)
            basket.items.create(product=product, quantity=1)
            order = Order.register(basket, site=request.site, comment='Запрос о поступлении')
            basket.delete()
        return Response(OrderSerializer(order, context=self.get_serializer_context()).data)

    @extend_schema(
        description='What the store assistant\'s stores have of the product to reserve: each of their stores tied to a '
                    'supplier, with the supplier\'s stock less the open reservations. Only for a store assistant, as '
                    'POST is.',
        parameters=[OpenApiParameter('product', int, required=True, description='The product, not a set')],
        responses={
            200: ReserveAvailabilitySerializer(many=True),
            400: RESERVABLE_ERRORS,
            403: FORBIDDEN,
        },
        methods=['GET']
    )
    @extend_schema(
        description='Reserves a product of the store\'s supplier for a customer, by a store assistant: the holder of the '
                    'store_assistant permission (being a superuser is not enough) who is an assistant of the store. '
                    'The order, of the customer\'s account found by the phone or created for it, is reserved '
                    '(status 3) and holds stock of that supplier alone until managers clear it. Managers are notified, and '
                    'the customer gets the SMS that the order is ready to pick up at the store.',
        request=ReserveSerializer,
        responses={
            200: OrderSerializer,
            400: RESERVE_ERRORS,
            403: FORBIDDEN,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['get', 'post'], pagination_class=None)
    def reserve(self, request):
        if not holds_api_permission(request, STORE_ASSISTANT):
            raise PermissionDenied()
        if request.method == 'GET':
            return self.reserve_availability(request)
        serializer = ReserveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        product, quantity = data['product'], data['quantity']

        stores = assisted_stores(request.user).select_related('city', 'site__profile')
        if 'store' in data:
            stores = stores.filter(pk=data['store'])
        stores = list(stores[:2])
        if not stores:
            raise ValidationError({'store': ['Вы не продавец этого магазина, или он не связан со складом' if 'store' in data
                                             else 'Ваш магазин не связан со складом']})
        if len(stores) > 1:
            raise ValidationError({'store': ['Укажите магазин']})
        store = stores[0]
        supplier = store.supplier_id

        with transaction.atomic():
            # The stock row is locked until the reservation commits, so that two can't take the last item
            stocks = Stock.objects.select_for_update().filter(product=product, supplier=supplier)
            if available_to_reserve(product, stocks).get(supplier, 0) < quantity:
                raise ValidationError({'quantity': ['Недостаточно товара на складе магазина']})

            # The customer's account, created silently as at checkout: the phone is not proven
            customer = ShopUser.objects.filter(phone=data['phone']).first()
            if customer is None:
                customer = ShopUser.objects.create_user(data['phone'])
                customer.name = data['name']
                customer.save(update_fields=['name'])

            site = store.site
            assistant = request.user.name or request.user.phone
            order = Order.objects.create(
                user=customer,
                site=site,
                status=Order.STATUS_RESERVED,
                store=store,
                reserve_supplier_id=supplier,
                delivery=Order.DELIVERY_SELF,
                name=data['name'],
                phone=data['phone'],
                delivery_handing_date=data['date'],
                seller=Order.default_seller(),
                manager_comment=f'Резерв в магазине {store.city.name}, {store.address}. Продавец: {assistant}',
            )
            # Priced as Order.register() prices a retail or wholesale item, with the product's own discount
            precision = Decimal('0.01') if site.profile.wholesale else Decimal('1')
            order.items.create(
                product=product,
                product_price=product.site_price(site).quantize(precision, rounding=ROUND_UP),
                val_discount=product.site_val_discount(site),
                quantity=quantity,
            )
        return Response(OrderSerializer(order, context=self.get_serializer_context()).data)

    @extend_schema(
        description='The orders reserved at the store assistant\'s stores (status 3), by store: each of their stores tied to '
                    'a supplier, also one with no reservations, and its orders by collection date. Only for a store '
                    'assistant, as orders/reserve/ is.',
        responses={200: StoreReservationsSerializer(many=True), 403: FORBIDDEN},
    )
    @action(detail=False, methods=['get'], pagination_class=None)
    def reservations(self, request):
        if not holds_api_permission(request, STORE_ASSISTANT):
            raise PermissionDenied()
        stores = list(assisted_stores(request.user).select_related('city').order_by('city__name', 'address'))
        # the totals and discounts of the items look up the order's site profile
        orders = Order.objects.filter(status=Order.STATUS_RESERVED, store__in=stores).order_by('delivery_handing_date', 'id') \
            .select_related('site__profile').prefetch_related(Prefetch('items', queryset=OrderItem.objects.select_related('product')))
        by_store = {store.pk: [] for store in stores}
        for order in orders:
            by_store[order.store_id].append(order)
        results = [{'store': store, 'orders': by_store[store.pk]} for store in stores]
        return Response(StoreReservationsSerializer(results, many=True, context=self.get_serializer_context()).data)

    @extend_schema(
        description='A store assistant closes an order reserved at one of their stores: the customer has collected it '
                    '(done), or it is canceled. Its stock is free again, the manager\'s comment says so, and the '
                    'alert of a missed collection date goes. Nothing is sent to the customer. A staff page holding '
                    'the order\'s lock loses it.',
        request=ReservationCloseSerializer,
        responses={
            204: None,
            400: OpenApiResponse(ErrorDetailSerializer, description='No outcome given, or the order is not reserved any more'),
            403: FORBIDDEN,
            404: NOT_FOUND,
        },
    )
    @action(detail=True, methods=['post'])
    def reservation(self, request, pk=None):
        if not holds_api_permission(request, STORE_ASSISTANT):
            raise PermissionDenied()
        serializer = ReservationCloseSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({'detail': RESERVATION_OUTCOME}, status=status.HTTP_400_BAD_REQUEST)
        new_status, comment = RESERVATION_OUTCOMES[serializer.validated_data['status']]
        pk = order_id(pk)
        with transaction.atomic():
            order = order_lock.locked_order(pk)
            if order is None or order.store_id is None or not assisted_stores(request.user).filter(pk=order.store_id).exists():
                raise NotFound()
            if order.status != Order.STATUS_RESERVED:
                return Response({'detail': RESERVATION_CLOSED}, status=status.HTTP_400_BAD_REQUEST)
            assistant = request.user.name or request.user.phone
            write_order(order, {'status': new_status, 'alert': without_alert(order.alert, RESERVATION_EXPIRED_ALERT)},
                        {'manager_comment': f'{comment}. Продавец: {assistant}'}, request.user, f'продавцом {assistant}')
        return Response(status=status.HTTP_204_NO_CONTENT)

    def reserve_availability(self, request):
        serializer = ReservableSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        product = serializer.validated_data['product']
        stores = list(assisted_stores(request.user).select_related('city').order_by('city__name', 'address'))
        available = available_to_reserve(product, Stock.objects.filter(product=product, supplier__in={store.supplier_id for store in stores}))
        results = [{'store': store, 'available': max(available.get(store.supplier_id, 0), 0)} for store in stores]
        return Response(ReserveAvailabilitySerializer(results, many=True, context=self.get_serializer_context()).data)

    @extend_schema(
        request=inline_serializer('Payment', fields={'return_url': serializers.CharField(required=False)}),
        responses={
            200: OpenApiResponse(
                response={
                    'type': 'object',
                    'properties': {
                        'location': {'type': 'string'},
                    },
                }
            ),
            403: FORBIDDEN,
            404: NOT_FOUND,
            409: OpenApiResponse(ErrorDetailSerializer, description='The order can\'t be paid online now: it is paid, '
                                                                    'not collected yet, to be paid otherwise, or staff '
                                                                    'have to correct it first'),
            502: OpenApiResponse(ErrorDetailSerializer, description='The payment service refused the payment'),
        },
        methods=['POST']
    )
    @action(detail=True, methods=['post'])
    def pay(self, request, pk=None):
        """ A new YooKassa payment of the caller's order, the address of its page to send the customer to """
        order = self.get_object()
        # get_queryset() gives pay only the caller's orders; should reads_all() take it in, staff still pay only their own
        if order.user_id != request.user.pk:
            raise PermissionDenied()
        requested = request.data.get('return_url') if hasattr(request.data, 'get') else None
        try:
            location = create_payment(order, return_url(order, requested, request.site))
        except PaymentRefused as e:
            return Response({'detail': str(e)}, status=status.HTTP_409_CONFLICT)
        except PaymentFailed:
            # YooKassa's refusal is in English and meant for developers, payments.py logs it
            return Response({'detail': PAYMENT_FAILED}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'location': location})

    @extend_schema(
        description='The bill of a bank-transfer order of the caller\'s, an HTML page to print, with its images inside.',
        responses={(200, 'text/html'): OpenApiTypes.STR, 403: FORBIDDEN, 404: NOT_FOUND},
    )
    @action(detail=True, methods=['get'], renderer_classes=[StaticHTMLRenderer])
    def bill(self, request, pk=None):
        order = self.get_object()
        if order.payment != Order.PAYMENT_TRANSFER:
            raise NotFound()
        # the template takes the default seller's details for an order without a seller
        seller = order.seller
        if seller is None or not seller.name:
            seller = Contractor.objects.filter(pk=config.sw_default_seller).first()
        html = render_to_string('shop/order/bill.html', {
            'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
            'default_seller': seller,
            'order': order,
            'images': bill_images(seller),
        })
        return Response(html)

    @extend_schema(
        description='The receipt of a paid order of the caller\'s at the fiscal data operator, as its `receipt_url`. '
                    'When the order doesn\'t have it yet, it is looked up at YooKassa, and kept once registered.',
        responses={
            200: OpenApiResponse(
                response={
                    'type': 'object',
                    'properties': {
                        'url': {'type': 'string', 'nullable': True},
                    },
                    'required': ['url'],
                }
            ),
            403: FORBIDDEN,
            404: NOT_FOUND,
        },
    )
    @action(detail=True, methods=['get'])
    def receipt(self, request, pk=None):
        order = self.get_object()
        url = PosTerminal.order_receipt_url(order)
        if url is None and order.paid:
            # as integrations.yookassa.views.receipt, for the receipt that get_receipt() still waits for: nothing to
            # look up without a YooKassa payment
            fiscal = find_receipt(order)
            if fiscal is not None and fiscal['registration'] == 'succeeded':
                update_order.delay(order.pk, {'meta': {'fiscalInfo': fiscal}})
                url = PosTerminal.order_receipt_url(order, fiscal)
        return Response({'url': url})

    @extend_schema(
        request=None,
        responses={
            200: OpenApiResponse(
                response={
                    'type': 'object',
                    'properties': {
                        'id': {'type': 'integer', 'nullable': True},
                    },
                    'required': ['id'],
                }
            ),
            403: FORBIDDEN,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'])
    def last(self, request):
        queryset = self.get_queryset().order_by('-id').values_list('id', flat=True)
        last = queryset.exclude(status__in=[Order.STATUS_DONE, Order.STATUS_FINISHED, Order.STATUS_CANCELED]).first()
        return Response({
            'id': last
        })

    @extend_schema(
        description='The latest order of the caller\'s that can be paid online now, as its `payable` tells, or null.',
        request=None,
        responses={
            200: OpenApiResponse(
                response={
                    'type': 'object',
                    'properties': {
                        'id': {'type': 'integer', 'nullable': True},
                    },
                    'required': ['id'],
                }
            ),
            403: FORBIDDEN,
        },
        methods=['POST']
    )
    @action(detail=False, methods=['post'])
    def unpaid(self, request):
        # The latest order that the customer can pay online now, as its `payable` tells
        candidates = awaiting_payment(self.get_queryset()).order_by('-id').select_related('site__profile', 'seller')
        unpaid = next((order.id for order in candidates.prefetch_related('items') if payable(order)), None)
        return Response({
            'id': unpaid
        })


class SerialViewSet(viewsets.ModelViewSet):
    serializer_class = SerialSerializer
    queryset = Serial.objects.none()  # model for the API schema, get_queryset() needs a request
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = Serial.objects.filter(user=self.request.user)
        return queryset

    def destroy(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)

    def update(self, request, *args, **kwargs):
        raise MethodNotAllowed(request.method)


class WarrantyCardView(views.APIView):
    @extend_schema(
        responses={
            200: OpenApiResponse(
                response={
                    'type': 'object',
                    'properties': {
                        'html': {'type': 'string'},
                    },
                    'required': ['html'],
                },
                description='Warranty card to print',
            ),
            400: OpenApiResponse(
                response={
                    'type': 'object',
                    'properties': {
                        'code': {'type': 'array', 'items': {'type': 'string'}},
                    },
                },
                description='The shop has not sold a product with this serial number',
            ),
        },
    )
    def get(self, request, code):
        # in any case, as Serial.register() matches them, which also lets the lookup use the index of the serial numbers
        item = OrderItem.objects.filter(serial_number__iexact=code.strip()).order_by('-order__created').first()
        if item is None:
            return Response({'code': ['Изделие с таким серийным номером не покупалось в нашем интернет-магазине']}, status=status.HTTP_400_BAD_REQUEST)

        context = {
            'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
            # Named on the card when the order has no seller of its own
            'default_seller': Order.default_seller(),
            'order': item.order,
            'product': item.product,
            'serial_number': item.serial_number,
            'admin': False
        }

        rendered = render_to_string('shop/warrantycard/common.html', context)

        return Response({
            "html": rendered
        })
