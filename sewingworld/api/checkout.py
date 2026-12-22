"""
The checkout steps of an order placed from a storefront's cart, while it is new: the buyer gives their details
(OrderViewSet.update()), chooses the delivery (delivery/) and completes the checkout (complete/), which sends the
notices of the new order that still wait (shop/checkout.py).

The delivery is one of the site's DeliveryOption rows, without a price: the managers agree on it. Pickup is at one of
the site's stores that have a warehouse. CDEK, through the CDEK account of the order's seller, brings the order to a
pickup point or a parcel locker, which the buyer finds by the city (delivery/cdek/cities/, delivery/cdek/points/), or
to the door of the order's address. The CDEK choice is a draft shipment (shop.models.Shipment), whose point is read
again from CDEK rather than taken from the buyer.
"""
import logging
from functools import partial

from django.db import transaction
from django.utils import timezone

from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.response import Response

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, inline_serializer

from integrations.cdek import places
from integrations.cdek.client import CdekError
from integrations.cdek.tasks import seller_account
from shop import order_lock
from shop.checkout import BUYER_NOTICE_DELAY, MANAGER_MAIL_DELAY
from shop.models import DeliveryOption, Order, Shipment, StaffNotification, Store
from shop.tasks.admin import notify_manager
from shop.tasks.metrika import ym_upload_user
from shop.tasks.user_interaction import notify_user_order_new_mail, notify_user_order_new_sms
from shop.tasks.workflow import write_order
from sewingworld.serializers.checkout import CdekCitySerializer, CdekPointSerializer, DeliveryChoiceSerializer, \
    DeliveryOptionSerializer
from sewingworld.serializers.common import ErrorDetailSerializer, validation_error_serializer
from sewingworld.serializers.orders import OrderSerializer

from .common import FORBIDDEN, NOT_FOUND, ORDER_IN_WORK, THROTTLED, order_id, shown

logger = logging.getLogger('cdek')

NOT_OFFERED = 'Этот способ доставки недоступен, выберите другой'
STORE_NOT_OFFERED = 'Выберите магазин из списка'
CDEK_NEEDED = 'Выберите, куда СДЭК доставит заказ'
POINT_GONE = 'СДЭК не выдаёт заказы в этом пункте, выберите другой'
CITY_UNKNOWN = 'Выберите город из списка'
CDEK_FAILED = 'СДЭК не отвечает. Попробуйте ещё раз или выберите другой способ доставки.'
SHIPPED = 'Доставку заказа уже оформил менеджер'
DELIVERY_NEEDED = 'Выберите способ доставки'
NAME_NEEDED = 'Укажите имя получателя'
CITY_NEEDED = 'Укажите город'
ADDRESS_NEEDED = 'Укажите адрес доставки'
QUERY_TOO_SHORT = 'Введите хотя бы две буквы названия'

# The actions of the checkout steps, limited per buyer (CheckoutUserThrottle)
CHECKOUT_ACTIONS = ('delivery', 'cdek_cities', 'cdek_points', 'complete')
# The ways of delivery that bring the order to the buyer's address
TO_ADDRESS = (Order.DELIVERY_COURIER, Order.DELIVERY_TRANSPORT, Order.DELIVERY_POST)
POINT_KINDS = {Shipment.MODE_OFFICE: 'пункт выдачи', Shipment.MODE_POSTAMAT: 'постамат'}

IN_WORK = OpenApiResponse(ErrorDetailSerializer, description='The order is no longer new, or wasn\'t placed from the '
                                                             'cart: only managers change it')
COMPLETION_ERRORS = inline_serializer('CompletionValidationError', fields={
    name: serializers.ListField(child=serializers.CharField(), required=False) for name in ('name', 'city', 'address', 'delivery')
})


def query_errors(name, *params):
    """ The body of a search's 400: messages for the invalid parameters, or the detail while the site doesn't offer CDEK """
    return inline_serializer(name, fields={
        'detail': serializers.CharField(required=False),
        **{param: serializers.ListField(child=serializers.CharField(), required=False) for param in params},
    })


CDEK_UNAVAILABLE = OpenApiResponse(ErrorDetailSerializer, description='CDEK didn\'t answer; try again, or choose '
                                                                      'another way of delivery')


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = ORDER_IN_WORK


class CdekUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = CDEK_FAILED


def pickup_stores(site):
    """ The site's stores where buyers pick orders up: those that have a warehouse """
    return (Store.objects.filter(site=site, enabled=True, supplier__isnull=False).select_related('city__country')
            .order_by('city__name', 'address', 'pk'))


def offered(order):
    """
    The site's ways of delivery that the order can have, with the stores of pickup and the CDEK account of the order's
    seller: pickup only with stores, CDEK only with the account
    """
    stores = list(pickup_stores(order.site))
    account = seller_account(order)
    options = [option for option in DeliveryOption.objects.filter(site=order.site, enabled=True)
               if (option.delivery != Order.DELIVERY_SELF or stores)
               and (option.delivery != Order.DELIVERY_CDEK or account is not None)]
    return options, stores, account


def ask_cdek(call, *args):
    """ The answer of a call to CDEK; a failure of CDEK or of the network answers 503 """
    try:
        return call(*args)
    except (CdekError, OSError, ValueError) as error:  # ValueError: a reply that isn't JSON
        logger.warning('CDEK failed at checkout in %s: %r', call.__name__, error)
        raise CdekUnavailable() from error


def clipped(value, field):
    """ The value as long as the shipment's field takes: CDEK allows longer names and addresses """
    return value[:Shipment._meta.get_field(field).max_length]


def cdek_destination(account, choice):
    """ The draft's destination and the order's delivery_info for the buyer's CDEK choice, as CDEK gives them """
    errors = {name: [CDEK_NEEDED] for name in ('mode', 'city_code') if not choice.get(name)}
    if choice.get('mode') == Shipment.MODE_DOOR and choice.get('point_code'):
        errors['point_code'] = ['До двери пункт выдачи не выбирают']
    elif choice.get('mode') in POINT_KINDS and not choice.get('point_code'):
        errors['point_code'] = [CDEK_NEEDED]
    if errors:
        raise ValidationError(errors)
    if choice['mode'] == Shipment.MODE_DOOR:
        city = ask_cdek(places.city, account, choice['city_code'])
        if city is None:
            raise ValidationError({'city_code': [CITY_UNKNOWN]})
        destination = {'mode': Shipment.MODE_DOOR, 'point_code': '', 'point_address': '', 'city_code': city['code'],
                       'city': clipped(city['name'], 'city')}
        return destination, f'СДЭК до двери, {city["name"]}'
    point = ask_cdek(places.point, account, choice['point_code'])
    if point is None or point['mode'] != choice['mode']:
        raise ValidationError({'point_code': [POINT_GONE]})
    address = ', '.join(filter(None, (point['city'], point['address'])))
    destination = {'mode': point['mode'], 'point_code': point['code'], 'point_address': clipped(address, 'point_address'),
                   'city_code': point['city_code'], 'city': clipped(point['city'], 'city')}
    return destination, f'СДЭК, {POINT_KINDS[point["mode"]]} {point["code"]}: {address}'


def active_shipment(order):
    """ The locked order's shipment that isn't cancelled, locked too """
    return Shipment.objects.select_for_update().filter(order=order).exclude(state=Shipment.STATE_CANCELLED).first()


def missing_details(order):
    """ What the order lacks for its checkout to be completed, by field """
    errors = {}
    if not order.name.strip():
        errors['name'] = [NAME_NEEDED]
    if not order.city.strip():
        errors['city'] = [CITY_NEEDED]
    shipment = active_shipment(order) if order.delivery == Order.DELIVERY_CDEK else None
    if order.delivery == Order.DELIVERY_UNKNOWN and offered(order)[0]:
        errors['delivery'] = [DELIVERY_NEEDED]
    elif order.delivery == Order.DELIVERY_CDEK and shipment is None:
        errors['delivery'] = [CDEK_NEEDED]
    door = shipment is not None and shipment.mode == Shipment.MODE_DOOR
    if (order.delivery in TO_ADDRESS or door) and not order.address.strip():
        errors['address'] = [ADDRESS_NEEDED]
    return errors


def queue_notices(order_id, user_id, manager_mail, buyer_notices, metrika):
    """ The notices that completing the checkout sends, see shop/checkout.py """
    if manager_mail:
        notify_manager.delay(order_id)
    if buyer_notices:
        notify_user_order_new_mail.delay(order_id)
        notify_user_order_new_sms.delay(order_id)
    if metrika:  # the contact again, with the address the buyer may have given since
        ym_upload_user.delay(user_id, order_id)


def completion_notices(order, now):
    """ queue_notices() for the order completed now: the notices that still wait """
    waited = now - order.created
    manager_mail = (waited < MANAGER_MAIL_DELAY
                    and StaffNotification.MAIL in StaffNotification.channels(StaffNotification.order_event(order)))
    metrika = not order.integration_id and bool(order.meta) and 'clientID' in order.meta
    return partial(queue_notices, order.pk, order.user_id, manager_mail, waited < BUYER_NOTICE_DELAY, metrika)


class CheckoutMixin:
    """ The checkout's actions of OrderViewSet, on the caller's own orders """

    def checkout_order(self, pk, locked=False):
        """
        The caller's order in checkout: new and placed from the cart, otherwise 409; another's or a missing one is 404.
        locked locks it in the current transaction.
        """
        pk = order_id(pk)
        if locked:
            order = order_lock.locked_order(pk, user=self.request.user)
        else:
            order = Order.objects.select_related('site', 'seller__cdek_account').filter(pk=pk, user=self.request.user).first()
        if order is None:
            raise NotFound()
        if order.status != Order.STATUS_NEW or not order.basket_checkout_key:
            raise Conflict()
        return order

    def order_response(self, pk):
        order = shown(Order.objects.filter(pk=pk)).get()
        return Response(OrderSerializer(order, context=self.get_serializer_context()).data)

    def cdek_account(self, order):
        """ The account that the order's CDEK choice goes through, while the site offers CDEK """
        options, _, account = offered(order)
        if not any(option.delivery == Order.DELIVERY_CDEK for option in options):
            raise ValidationError({'detail': NOT_OFFERED})
        return account

    @extend_schema(
        methods=['GET'],
        description='The ways of delivery that the site offers for the order, in their order, without prices: the '
                    'managers agree on them.',
        responses={200: DeliveryOptionSerializer(many=True), 403: FORBIDDEN, 404: NOT_FOUND, 409: IN_WORK, 429: THROTTLED},
    )
    @extend_schema(
        methods=['PUT'],
        description='Chooses the delivery of the order: one of GET delivery/, with the store of pickup, or where CDEK '
                    'brings it (a pickup point or parcel locker of delivery/cdek/points/, or the door of the order\'s '
                    'address in a city of delivery/cdek/cities/, which becomes the order\'s city). The change goes '
                    'into the order\'s history.',
        request=DeliveryChoiceSerializer,
        responses={
            200: OrderSerializer,
            400: validation_error_serializer(DeliveryChoiceSerializer),
            403: FORBIDDEN, 404: NOT_FOUND,
            409: OpenApiResponse(ErrorDetailSerializer, description='The order is no longer new or wasn\'t placed from '
                                                                    'the cart, or its CDEK order exists already'),
            429: THROTTLED, 503: CDEK_UNAVAILABLE,
        },
    )
    @action(detail=True, methods=['get', 'put'], pagination_class=None)
    def delivery(self, request, pk=None):
        order = self.checkout_order(pk)
        options, stores, account = offered(order)
        if request.method == 'GET':
            context = {**self.get_serializer_context(), 'stores': stores}
            return Response(DeliveryOptionSerializer(options, many=True, context=context).data)

        serializer = DeliveryChoiceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        choice = serializer.validated_data
        option = next((option for option in options if option.delivery == choice['delivery']), None)
        if option is None:
            raise ValidationError({'delivery': [NOT_OFFERED]})
        fields = {'delivery': option.delivery, 'store_id': None, 'delivery_info': ''}
        destination = None
        if option.delivery == Order.DELIVERY_SELF:
            store = next((store for store in stores if store.pk == choice.get('store')), None)
            if store is None:
                raise ValidationError({'store': [STORE_NOT_OFFERED]})
            fields['store_id'] = store.pk
        elif option.delivery == Order.DELIVERY_CDEK:
            # CDEK is asked before the order is locked, so that a slow answer holds no lock
            destination, fields['delivery_info'] = cdek_destination(account, choice)
            if destination['mode'] == Shipment.MODE_DOOR:
                fields['city'] = destination['city']  # of the address the parcel is brought to

        with transaction.atomic():
            order = self.checkout_order(pk, locked=True)
            current = active_shipment(order)
            if current is not None and current.state != Shipment.STATE_DRAFT:
                raise Conflict(SHIPPED)
            if destination is not None and getattr(seller_account(order), 'pk', None) != account.pk:
                raise ValidationError({'delivery': [NOT_OFFERED]})  # the seller has changed meanwhile
            write_order(order, fields, {}, request.user, 'покупателем')
            if destination is None:
                if current is not None:
                    current.delete()
            elif current is None:
                Shipment.objects.create(order=order, account=account, origin=Shipment.ORIGIN_BUYER,
                                        state=Shipment.STATE_DRAFT, **destination)
            else:
                for field, value in {'account': account, 'origin': Shipment.ORIGIN_BUYER, **destination}.items():
                    setattr(current, field, value)
                current.save()
        return self.order_response(order.pk)

    @extend_schema(
        description='CDEK\'s cities whose names start with the query, for the CDEK choice of the order\'s delivery.',
        parameters=[OpenApiParameter('q', str, required=True, description='The beginning of the city\'s name')],
        responses={200: CdekCitySerializer(many=True), 400: query_errors('CdekCitiesQueryError', 'q'), 403: FORBIDDEN, 404: NOT_FOUND,
                   409: IN_WORK, 429: THROTTLED, 503: CDEK_UNAVAILABLE},
    )
    @action(detail=True, methods=['get'], url_path='delivery/cdek/cities', pagination_class=None)
    def cdek_cities(self, request, pk=None):
        query = request.query_params.get('q', '').strip()
        if len(query) < 2:
            raise ValidationError({'q': [QUERY_TOO_SHORT]})
        account = self.cdek_account(self.checkout_order(pk))
        return Response(CdekCitySerializer(ask_cdek(places.cities, account, query), many=True).data)

    @extend_schema(
        description='The CDEK pickup points or parcel lockers of the city where the buyer can take the order.',
        parameters=[
            OpenApiParameter('city', int, required=True, description='CDEK\'s code of the city, see delivery/cdek/cities/'),
            OpenApiParameter('mode', str, required=True, enum=[Shipment.MODE_OFFICE, Shipment.MODE_POSTAMAT]),
        ],
        responses={200: CdekPointSerializer(many=True), 400: query_errors('CdekPointsQueryError', 'city', 'mode'),
                   403: FORBIDDEN, 404: NOT_FOUND,
                   409: IN_WORK, 429: THROTTLED, 503: CDEK_UNAVAILABLE},
    )
    @action(detail=True, methods=['get'], url_path='delivery/cdek/points', pagination_class=None)
    def cdek_points(self, request, pk=None):
        params = PointsQuerySerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        account = self.cdek_account(self.checkout_order(pk))
        found = ask_cdek(places.points, account, params.validated_data['city'], params.validated_data['mode'])
        return Response(CdekPointSerializer(found, many=True).data)

    @extend_schema(
        description='Completes the checkout of the order: the notices of the new order that still wait go now. A '
                    'completed order answers as it is.',
        request=None,
        responses={
            200: OrderSerializer,
            400: COMPLETION_ERRORS,
            403: FORBIDDEN, 404: NOT_FOUND, 409: IN_WORK, 429: THROTTLED,
        },
    )
    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        with transaction.atomic():
            order = order_lock.locked_order(order_id(pk), user=request.user)
            if order is None:
                raise NotFound()
            if order.checkout_completed is None:
                if not order.in_checkout:
                    raise Conflict()
                errors = missing_details(order)
                if errors:
                    raise ValidationError(errors)
                now = timezone.now()
                write_order(order, {'checkout_completed': now}, {}, request.user, 'покупателем')
                transaction.on_commit(completion_notices(order, now), robust=True)
        return self.order_response(order.pk)


class PointsQuerySerializer(serializers.Serializer):
    city = serializers.IntegerField(min_value=1, max_value=2 ** 31 - 1)
    mode = serializers.ChoiceField((Shipment.MODE_OFFICE, Shipment.MODE_POSTAMAT))
