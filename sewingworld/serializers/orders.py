import re

from django.utils import timezone

from rest_framework import serializers

from drf_spectacular.utils import extend_schema_field

from integrations.yookassa.payments import payable
from shop.models import Order, OrderItem, PosTerminal, Product, ProductSet, Serial, Shipment, ShopUserManager

from .checkout import OrderShipmentSerializer
from .common import NonNullModelSerializer, NumberReadOnlyField
from .content import StoreListSerializer
from .shopping import BasketItemProductSerializer, ComparisonSerializer
from .users import PhoneValidator


class OrderItemSerializer(serializers.ModelSerializer):
    product = BasketItemProductSerializer(read_only=True)
    cost = NumberReadOnlyField()
    discount = NumberReadOnlyField()
    discount_text = serializers.ReadOnlyField()
    price = NumberReadOnlyField()

    class Meta:
        model = OrderItem
        fields = ('product', 'cost', 'price', 'product_price', 'quantity', 'total', 'discount', 'discount_text')


class OrderReceiptMixin(serializers.Serializer):
    """ The link to the receipt of a paid order at the fiscal data operator; OrderViewSet selects the terminals it needs """
    receipt_url = serializers.SerializerMethodField(help_text='The receipt at the fiscal data operator, once the paid order has it')

    def get_receipt_url(self, obj) -> str | None:
        return PosTerminal.order_receipt_url(obj)


class OrderPaymentMixin(serializers.Serializer):
    """ Whether the order can be paid online now: the storefronts show the pay button by it """
    payable = serializers.SerializerMethodField(help_text='Whether the customer can pay the order online now, '
                                                          'see orders/{id}/pay/')

    def get_payable(self, obj) -> bool:
        return payable(obj)


class OrderCheckoutMixin(serializers.Serializer):
    """ Whether the buyer can still go through the checkout steps of the order, see sewingworld/api/checkout.py """
    in_checkout = serializers.BooleanField(read_only=True, help_text='Whether the buyer can still go through the checkout '
                                                                     'steps: a new order placed from the cart whose '
                                                                     'checkout isn\'t completed (orders/{id}/complete/)')


def active_shipment(order):
    """ The order's shipment that isn't cancelled, from the shipments that shown() prefetches, or None """
    shipments = getattr(order, 'active_shipments', None)
    if shipments is None:
        shipments = order.shipments.exclude(state=Shipment.STATE_CANCELLED)[:1]
    return next(iter(shipments), None)


class OrderListSerializer(OrderReceiptMixin, OrderPaymentMixin, OrderCheckoutMixin, serializers.ModelSerializer):
    total = NumberReadOnlyField()
    status_text = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ('id', 'total', 'created', 'status', 'status_text', 'payment', 'paid', 'payable', 'receipt_url',
                  'in_checkout')

    def get_status_text(self, obj) -> str:
        return obj.get_status_display()


class OrderSerializer(OrderReceiptMixin, OrderPaymentMixin, OrderCheckoutMixin, serializers.ModelSerializer):
    items = serializers.SerializerMethodField()
    total = NumberReadOnlyField()
    status_text = serializers.SerializerMethodField()
    payment_text = serializers.SerializerMethodField()
    delivery_text = serializers.SerializerMethodField()
    store = StoreListSerializer(read_only=True, allow_null=True)
    shipment = serializers.SerializerMethodField(help_text='Where CDEK delivers the order, of delivery 12')

    class Meta:
        model = Order
        fields = ('id', 'created', 'status', 'status_text', 'payment', 'payment_text', 'paid', 'payable', 'total',
                  'delivery', 'delivery_text', 'delivery_price', 'delivery_tracking_number', 'delivery_info',
                  'delivery_dispatch_date', 'delivery_handing_date', 'delivery_time_from', 'delivery_time_till',
                  'store', 'shipment', 'name', 'phone', 'email', 'postcode', 'city', 'address', 'is_firm', 'firm_name',
                  'firm_address', 'firm_details', 'items', 'comment', 'receipt_url', 'in_checkout', 'checkout_completed')

    @extend_schema_field(OrderItemSerializer(many=True))
    def get_items(self, obj):
        # Their products priced for the order's site: read through another storefront, a customer's order would tell
        # that site's prices of any product, a dealer's price among them
        return OrderItemSerializer(obj.items.all(), many=True, context={**self.context, 'site': obj.site}).data

    @extend_schema_field(OrderShipmentSerializer(allow_null=True))
    def get_shipment(self, obj):
        shipment = active_shipment(obj) if obj.delivery == Order.DELIVERY_CDEK else None
        return OrderShipmentSerializer(shipment).data if shipment is not None else None

    def get_status_text(self, obj) -> str:
        return obj.get_status_display()

    def get_payment_text(self, obj) -> str:
        return obj.get_payment_display()

    def get_delivery_text(self, obj) -> str:
        return obj.get_delivery_display()


class OrderItemFullSerializer(serializers.ModelSerializer):
    price = NumberReadOnlyField(help_text='Sum of the item after the discount')
    discount = NumberReadOnlyField(help_text='Discount on a unit')

    class Meta:
        model = OrderItem
        exclude = ('order',)
        read_only_fields = tuple(field.name for field in OrderItem._meta.concrete_fields)


class OrderFullSerializer(serializers.ModelSerializer):
    """
    Any order as a whole, for the holder of the api_read_orders permission: all but the checkout's idempotency key, the
    admin's lock and the recipient for CDEK, which only the admin has. Related objects are ids.
    """
    items = OrderItemFullSerializer(many=True, read_only=True)
    products_price = NumberReadOnlyField()
    total = NumberReadOnlyField()
    status_text = serializers.SerializerMethodField()
    payment_text = serializers.SerializerMethodField()
    delivery_text = serializers.SerializerMethodField()
    # a read-only field loses allow_blank, which lets the schema have a blank address
    email = serializers.EmailField(read_only=True, allow_blank=True)

    class Meta:
        model = Order
        exclude = ('basket_checkout_key', 'owner', 'lock_token', 'locked_until', 'recipient_name', 'recipient_phone')
        # Read only, so all required in the schema: a customer's order (OrderList, Order) then doesn't pass for this one
        read_only_fields = tuple(field.name for field in Order._meta.concrete_fields)

    def get_status_text(self, obj) -> str:
        return obj.get_status_display()

    def get_payment_text(self, obj) -> str:
        return obj.get_payment_display()

    def get_delivery_text(self, obj) -> str:
        return obj.get_delivery_display()


class OrderActionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = ('name', 'email', 'postcode', 'city', 'address', 'comment')

    def validate_postcode(self, value):
        # Russian postcodes: the shops don't deliver abroad
        value = value.strip()
        if value and not re.fullmatch(r'[0-9]{6}', value):
            raise serializers.ValidationError('Индекс состоит из 6 цифр')
        return value


class SerialSerializer(serializers.ModelSerializer):
    class Meta:
        model = Serial
        exclude = ('id', 'user', 'comment')
        read_only_fields = ('purchase_date', 'product', 'order', 'approved')
        extra_kwargs = {
            'number': {'validators': []}  # we validate it in create method by ourselves
        }

    def create(self, validated_data):
        if validated_data['number'] is None or validated_data['number'].strip() == '':
            raise serializers.ValidationError("Необходимо указать серийный номер")
        request = self.context.get('request')
        serial = Serial.register(validated_data['number'], request.user)
        if serial is None:
            raise serializers.ValidationError("Серийный номер {} уже был ранее зарегистрирован".format(validated_data['number']))
        return serial


class PreorderSerializer(ComparisonSerializer):
    """ The product to ask about, see OrderViewSet.preorder """


class ReservableSerializer(ComparisonSerializer):
    """ A product that can be reserved, not a set: what GET orders/reserve/ asks about """
    product = serializers.IntegerField(help_text='The product, not a set')

    def validate_product(self, value):
        product = super().validate_product(value)
        if ProductSet.objects.filter(declaration=product).exists():
            raise serializers.ValidationError('Комплект нельзя зарезервировать, зарезервируйте его части')
        return product


class ReserveAvailabilitySerializer(serializers.Serializer):
    """ What one of the assistant's stores has of the product to reserve, see GET orders/reserve/ """
    store = StoreListSerializer(read_only=True)
    available = serializers.IntegerField(read_only=True, help_text='The supplier\'s stock less the open reservations')


class ReserveSerializer(ReservableSerializer):
    """ A product to reserve at a store for a customer, see OrderViewSet.reserve """
    quantity = serializers.IntegerField(min_value=1, max_value=1000)
    name = serializers.CharField(max_length=100, help_text='The customer\'s name')
    phone = serializers.CharField(max_length=30, validators=[PhoneValidator()], help_text='The customer\'s phone, a Russian one: +7 and ten digits, not Kazakhstan\'s +7 0, 6 or 7')
    date = serializers.DateField(help_text='When the customer collects the product, kept in delivery_handing_date')
    store = serializers.IntegerField(required=False, help_text='The store, needed only for an assistant of several stores')

    def validate_phone(self, value):
        return ShopUserManager.normalize_phone(value)

    def validate_date(self, value):
        if value < timezone.localdate():
            raise serializers.ValidationError('Дата резерва уже прошла')
        return value


class ReservedProductSerializer(NonNullModelSerializer):
    """ What a store assistant needs to know of a reserved product: no prices or stock of the site """
    class Meta:
        model = Product
        fields = ('id', 'code', 'title', 'whatis', 'article')


class ReservationItemSerializer(serializers.ModelSerializer):
    """ An item of a reservation at the price and discount fixed in the order when it was reserved """
    product = ReservedProductSerializer(read_only=True)
    discount = NumberReadOnlyField()
    discount_text = serializers.ReadOnlyField()
    price = NumberReadOnlyField(help_text='The item\'s sum with the discount')

    class Meta:
        model = OrderItem
        fields = ('product', 'product_price', 'quantity', 'discount', 'discount_text', 'price')


class ReservationSerializer(serializers.ModelSerializer):
    """ An order reserved at one of the store assistant's stores, see GET orders/reservations/ """
    items = ReservationItemSerializer(many=True, read_only=True)
    total = NumberReadOnlyField()

    class Meta:
        model = Order
        fields = ('id', 'created', 'name', 'phone', 'total', 'delivery_handing_date', 'items')


class StoreReservationsSerializer(serializers.Serializer):
    """ One of the store assistant's stores and the orders reserved there """
    store = StoreListSerializer(read_only=True)
    orders = ReservationSerializer(many=True, read_only=True)


class ReservationCloseSerializer(serializers.Serializer):
    """ How a reservation ends, see POST orders/{id}/reservation/ """
    status = serializers.ChoiceField(choices=[('done', 'выдан покупателю'), ('canceled', 'отменён')])
