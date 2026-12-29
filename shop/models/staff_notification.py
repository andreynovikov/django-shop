from django.db import models

__all__ = [
    'StaffNotification'
]


class StaffNotification(models.Model):
    """
    Which channels tell the managers of an event: a row per event of EVENTS, changed in the admin, which neither adds
    nor deletes them. An event without its row yet goes by its defaults; the admin's list creates the missing rows.
    Only the channels an event can go by count, whatever the others hold. The customers' notices are not here.

    The health notices (shop/health.py) never go nowhere: one that no checked channel takes goes to the alerts channel
    in Telegram, see health.routes().
    """
    MAIL, SMS, TELEGRAM = 'mail', 'sms', 'telegram'
    CHANNELS = (MAIL, SMS, TELEGRAM)

    ORDER, EXPRESS, RESERVATION = 'order', 'express', 'reservation'
    MARKETPLACE, REVIEW, PRICE_WATCH = 'marketplace', 'review', 'price_watch'
    IMPORT, IMPORT_RESULT, HEALTH = 'import', 'import_result', 'health'
    # The event's name and the channels it can go by, with whether it goes by each unless changed. Mail goes to the
    # managers' addresses of the site, SMS to the phones of the site and of the integration, Telegram to the staff
    # channel. In the admin's order.
    EVENTS = {
        ORDER: ('Новый заказ', {MAIL: True, SMS: False, TELEGRAM: False}),
        EXPRESS: ('Новый заказ с экспресс-доставкой', {MAIL: True, SMS: True, TELEGRAM: True}),
        RESERVATION: ('Новый резерв в магазине', {MAIL: True, SMS: False, TELEGRAM: True}),
        MARKETPLACE: ('Товар отключён от интеграции Wildberries', {SMS: True}),
        REVIEW: ('Новый обзор товара', {MAIL: True}),
        PRICE_WATCH: ('Новый или продлённый запрос «Хочу дешевле»', {MAIL: True, TELEGRAM: False}),
        IMPORT: ('Импорт 1С начат или прерван', {TELEGRAM: True}),
        IMPORT_RESULT: ('Результат импорта 1С', {MAIL: True, TELEGRAM: True}),
        HEALTH: ('Сбои интеграций, очередей и системы и их устранение', {MAIL: True, TELEGRAM: True}),
    }

    event = models.CharField('событие', max_length=20, primary_key=True,
                             choices=[(event, name) for event, (name, _) in EVENTS.items()])
    mail = models.BooleanField('почта', default=False)
    sms = models.BooleanField('SMS', default=False)
    telegram = models.BooleanField('Telegram', default=False)

    class Meta:
        verbose_name = 'оповещение менеджеров'
        verbose_name_plural = 'оповещения менеджеров'

    def __str__(self):
        return self.get_event_display()

    def available(self):
        """ The channels the event can go by """
        return set(self.EVENTS[self.event][1])

    @classmethod
    def channels(cls, event):
        """ The channels the event goes by now """
        defaults = cls.EVENTS[event][1]
        row = cls.objects.filter(pk=event).first()
        return {channel for channel, default in defaults.items() if (getattr(row, channel) if row else default)}

    @classmethod
    def order_event(cls, order):
        """ The event of a new order: a reservation (OrderViewSet.reserve()), an order with express delivery, or an order """
        if order.status == order.STATUS_RESERVED:
            return cls.RESERVATION
        if order.delivery == order.DELIVERY_EXPRESS:
            return cls.EXPRESS
        return cls.ORDER

    @classmethod
    def enabled(cls, event, channel):
        return channel in cls.channels(event)

    @classmethod
    def ensure(cls):
        """ Creates the rows of the events that have none, with their defaults """
        cls.objects.bulk_create([cls(event=event, **defaults) for event, (_, defaults) in cls.EVENTS.items()],
                                ignore_conflicts=True)
