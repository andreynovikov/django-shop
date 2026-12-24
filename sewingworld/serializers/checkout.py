"""
The checkout's choice of the delivery of a new order, see sewingworld/api/checkout.py: the site's ways of delivery,
CDEK's cities, points and prices, and the buyer's choice.
"""
from rest_framework import serializers

from drf_spectacular.utils import extend_schema_field

from shop.models import DeliveryOption, Order, Shipment

from .content import StoreListSerializer

# Where buyers may have CDEK bring an order now; one that goes to a parcel locker was placed when the site offered them
CHOICES = [choice for choice in Shipment.MODE_CHOICES if choice[0] != Shipment.MODE_POSTAMAT]
# How the buyer may pay for an order whose delivery is priced at checkout, see integrations/cdek/offers.py
PAYMENTS = [choice for choice in Order.PAYMENT_CHOICES if choice[0] in (Order.PAYMENT_CARD, Order.PAYMENT_COD)]


class DeliveryOptionSerializer(serializers.ModelSerializer):
    delivery = serializers.ChoiceField(Order.DELIVERY_CHOICES, help_text='The order\'s delivery once chosen')
    stores = serializers.SerializerMethodField(help_text='The stores to pick the order up at, of pickup (delivery 3); '
                                                         'empty for the other ways')
    cdek = serializers.SerializerMethodField(help_text='Whether the buyer chooses a CDEK pickup point or the door, '
                                                       'see delivery/cdek/cities/ and delivery/cdek/points/')
    notice = serializers.SerializerMethodField(help_text='Why only a manager can tell what CDEK\'s delivery of the order '
                                                         'costs; empty when delivery/cdek/quotes/ has its prices, and '
                                                         'for the other ways')

    class Meta:
        model = DeliveryOption
        fields = ('delivery', 'title', 'description', 'stores', 'cdek', 'notice')

    @extend_schema_field(StoreListSerializer(many=True))
    def get_stores(self, obj):
        if obj.delivery != Order.DELIVERY_SELF:
            return []
        return StoreListSerializer(self.context['stores'], many=True, context=self.context).data

    def get_cdek(self, obj) -> bool:
        return obj.delivery == Order.DELIVERY_CDEK

    def get_notice(self, obj) -> str:
        return self.context['cdek_notice'] if obj.delivery == Order.DELIVERY_CDEK else ''


class CdekCitySerializer(serializers.Serializer):
    code = serializers.IntegerField(help_text='CDEK\'s code of the city')
    name = serializers.CharField(help_text='The city with its district and region')


class CdekPointSerializer(serializers.Serializer):
    code = serializers.CharField(help_text='CDEK\'s code of the point')
    mode = serializers.ChoiceField(CHOICES[:1])
    name = serializers.CharField()
    city_code = serializers.IntegerField()
    city = serializers.CharField(allow_blank=True)
    postal_code = serializers.CharField(allow_blank=True)
    address = serializers.CharField(allow_blank=True)
    work_time = serializers.CharField(allow_blank=True)
    note = serializers.CharField(allow_blank=True, help_text='How to find the point')
    latitude = serializers.FloatField(allow_null=True)
    longitude = serializers.FloatField(allow_null=True)


class CdekPlaceSerializer(serializers.Serializer):
    """ Where CDEK brings the order; what is missing for the mode is refused with messages for the buyer """
    mode = serializers.ChoiceField(CHOICES, required=False, help_text='Where CDEK brings the order')
    city_code = serializers.IntegerField(min_value=1, max_value=2 ** 31 - 1, required=False,
                                         help_text='CDEK\'s code of the city, see delivery/cdek/cities/')
    point_code = serializers.CharField(max_length=50, required=False,
                                       help_text='The pickup point, see delivery/cdek/points/; none for the door')


class CdekTariffSerializer(serializers.Serializer):
    tariff_code = serializers.IntegerField(source='quote.tariff_code', help_text='CDEK\'s code of the tariff')
    price_card = serializers.DecimalField(max_digits=8, decimal_places=2, allow_null=True,
                                          help_text='The delivery of an order paid by card on the site (payment 2) once '
                                                    'managers have collected it; null when it can\'t be')
    price_cod = serializers.DecimalField(max_digits=8, decimal_places=2, allow_null=True,
                                         help_text='The delivery of an order paid on delivery (payment 4); null where CDEK '
                                                   'doesn\'t take the money')
    period_min = serializers.IntegerField(source='quote.period_min', help_text='Working days on the way, from')
    period_max = serializers.IntegerField(source='quote.period_max', help_text='Working days on the way, to')


class CdekQuotesSerializer(serializers.Serializer):
    tariffs = CdekTariffSerializer(many=True, help_text='The cheapest first; empty when only a manager can price the delivery')
    notice = serializers.CharField(allow_blank=True, help_text='What to tell the buyer when there are no prices')


class DeliveryChoiceSerializer(CdekPlaceSerializer):
    """
    The buyer's choice; the other fields are for CDEK: where it brings the order, and the tariff with the payment when
    delivery/cdek/quotes/ has the prices
    """
    delivery = serializers.IntegerField(help_text='One of the site\'s ways of delivery, see GET delivery/')
    store = serializers.IntegerField(required=False, allow_null=True, help_text='The store of pickup, one of its stores')
    tariff_code = serializers.IntegerField(min_value=1, max_value=2 ** 31 - 1, required=False,
                                           help_text='One of delivery/cdek/quotes/, with the payment')
    payment = serializers.ChoiceField(PAYMENTS, required=False, help_text='The payment, of a chosen tariff')


class OrderShipmentSerializer(serializers.ModelSerializer):
    """ Where CDEK delivers the order: the buyer's choice, or the CDEK order that staff attached """
    class Meta:
        model = Shipment
        fields = ('mode', 'point_code', 'point_address', 'city_code', 'city', 'tariff_code', 'period_min', 'period_max',
                  'cdek_number')
        read_only_fields = fields
