"""
Tasks that saving an order queues, they wait for the transaction to commit. The admin saves related
objects after the object itself, in save_related(): the items and boxes of an order. A task queued
at once could read them before they are saved, or act on a change that is rolled back. See settings.py on how to run.
"""
from unittest import mock

from django.contrib.sites.models import Site
from django.db import transaction
from django.test import TestCase

from sewingworld.models import SiteProfile
from integrations.ym.tasks import notify_order_status
from integrations.yookassa.tasks import notify_unpayable
from shop.models import Box, Contractor, Integration, Order, ShopUser
from shop.tasks import admin, metrika, user_interaction
from shop.tasks.admin import notify_manager_sms
from shop.tasks.user_interaction import notify_user_order_collected

from .fixtures import add_marketplace_sites, add_product


class Rollback(Exception):
    pass


class OrderStatusTests(TestCase):
    def setUp(self):
        add_marketplace_sites()  # saving a product put in an order looks them up
        self.user = ShopUser.objects.create(phone='+79161234567')

    def order(self, **fields):
        return Order.objects.create(user=self.user, site=Site.objects.get_current(), status=Order.STATUS_ACCEPTED, **fields)

    def test_marketplace_gets_the_boxes_filled_after_the_order(self):
        market = Site.objects.create(domain='market.yandex.ru', name='Яндекс Маркет')
        integration = Integration.objects.create(name='Маркет', utm_source='beru', source_site=market, target_site=Site.objects.get_current(),
                                                 output_template='beru', uses_api=True, enabled=True, settings={'ym_campaign': 1})
        order = self.order(integration=integration)
        order.items.create(product=add_product(1), product_price=1000, quantity=1)
        boxes_seen = []  # of the items, when the task is queued
        with mock.patch.object(notify_order_status, 'delay',
                               side_effect=lambda *args: boxes_seen.append([item.box_id for item in order.items.all()])) as delay:
            with self.captureOnCommitCallbacks(execute=True):
                order.status = Order.STATUS_COLLECTED
                order.save()
                box = Box.objects.create(order=order)
                order.items.update(box=box)  # as save_related() packs the items
                delay.assert_not_called()
            delay.assert_called_once_with(order.id, 'PROCESSING', 'READY_TO_SHIP')
        self.assertEqual(boxes_seen, [[box.pk]])

    def test_express_order_texts_the_site_managers_and_its_integration_ones(self):
        site = Site.objects.get_current()
        SiteProfile.objects.update_or_create(site=site, defaults={'manager_phones': '+79990000001, +79990000002'})
        integration = Integration.objects.create(name='Агрегатор', utm_source='agg', source_site=site, target_site=site,
                                                 manager_phones='+79990000002,+79990000003')
        cases = [
            ({}, ['+79990000001', '+79990000002']),
            ({'integration': integration}, ['+79990000001', '+79990000002', '+79990000003']),
        ]
        for fields, phones in cases:
            with self.subTest(**fields), mock.patch.object(notify_manager_sms, 'apply_async_on_commit') as queue:
                order = Order.objects.create(user=self.user, site=site, delivery=Order.DELIVERY_EXPRESS, **fields)
                self.assertEqual([call.args[0] for call in queue.call_args_list], [(order.id, phone) for phone in phones])
        SiteProfile.objects.filter(site=site).update(manager_phones='')
        site = Site.objects.get(pk=site.pk)  # get_current()'s cached one holds the profile as it was
        with mock.patch.object(notify_manager_sms, 'apply_async_on_commit') as queue:
            order = Order.objects.create(user=self.user, site=site, delivery=Order.DELIVERY_EXPRESS, integration=integration)
        self.assertEqual([call.args[0] for call in queue.call_args_list],
                         [(order.id, '+79990000002'), (order.id, '+79990000003')])
        with mock.patch.object(notify_manager_sms, 'apply_async_on_commit') as queue:
            Order.objects.create(user=self.user, site=site, delivery=Order.DELIVERY_EXPRESS)  # no phones at all
        queue.assert_not_called()

    def test_customer_is_told_once_the_status_is_saved(self):
        order = self.order(payment=Order.PAYMENT_CARD)
        with mock.patch.object(notify_user_order_collected, 'delay') as delay:
            with self.captureOnCommitCallbacks(execute=True):
                order.status = Order.STATUS_COLLECTED
                order.save()
                delay.assert_not_called()
            delay.assert_called_once_with(order.id)

    def test_payment_checked_once_the_items_are_saved(self):
        """
        A collected order to be paid by card or credit: whether it can be paid online is checked once its items are
        saved, after the order (integrations.yookassa.tasks.notify_unpayable)
        """
        for name, fields, checked in (
            ('card', {'payment': Order.PAYMENT_CARD}, True),
            ('credit', {'payment': Order.PAYMENT_CREDIT}, True),
            ('bank transfer, which has its bill', {'payment': Order.PAYMENT_TRANSFER}, False),
            ('cash', {'payment': Order.PAYMENT_CASH}, False),
            ('paid', {'payment': Order.PAYMENT_CARD, 'paid': True}, False),
        ):
            with self.subTest(name), mock.patch.object(notify_unpayable, 'delay') as delay:
                order = self.order(**fields)
                with self.captureOnCommitCallbacks(execute=True):
                    order.status = Order.STATUS_COLLECTED
                    order.save()
                    order.alert = 'Позвонить'  # saved again, collected still
                    order.save()
                    delay.assert_not_called()
                self.assertEqual(delay.call_args_list, [mock.call(order.id)] if checked else [])

    def test_payment_checked_again_when_what_decides_it_changes(self):
        """ Staff change a collected order's seller, payment or delivery: whether it can be paid online may change """
        seller = Contractor.objects.create(code='seller', name='ООО Продавец')
        order = self.order(payment=Order.PAYMENT_CASH)
        order.status = Order.STATUS_COLLECTED
        order.save()
        for name, change, checked in (
            ('the alert', {'alert': 'Позвонить'}, False),
            ('paid by card now', {'payment': Order.PAYMENT_CARD}, True),
            ('another seller', {'seller': seller}, True),
            ('the same seller', {'seller': seller}, False),
            ('the delivery', {'delivery_price': -100}, True),
            ('credit', {'payment': Order.PAYMENT_CREDIT}, True),
            ('bank transfer, which has its bill', {'payment': Order.PAYMENT_TRANSFER}, False),
        ):
            with self.subTest(name), mock.patch.object(notify_unpayable, 'delay') as delay:
                with self.captureOnCommitCallbacks(execute=True):
                    for field, value in change.items():
                        setattr(order, field, value)
                    order.save()
                self.assertEqual(delay.call_args_list, [mock.call(order.id)] if checked else [])
        # nor once it is paid, or past collection
        for change in ({'payment': Order.PAYMENT_CARD, 'paid': True}, {'paid': False, 'status': Order.STATUS_SENT}):
            with mock.patch.object(notify_unpayable, 'delay') as delay, self.captureOnCommitCallbacks(execute=True):
                for field, value in change.items():
                    setattr(order, field, value)
                order.save()
            delay.assert_not_called()

    def test_status_rolled_back_is_not_told(self):
        order = self.order(payment=Order.PAYMENT_CARD)
        with mock.patch.object(notify_user_order_collected, 'delay') as delay:
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(Rollback), transaction.atomic():
                    order.status = Order.STATUS_COLLECTED
                    order.save()
                    raise Rollback
            delay.assert_not_called()


class DeletedOrderTests(TestCase):
    """ Staff delete bad orders in the admin, often before the notices delayed for them are due """

    def test_tasks_of_a_deleted_order_finish_doing_nothing(self):
        user = ShopUser.objects.create(phone='+79161234567')
        order = Order.objects.create(user=user, site=Site.objects.get_current())
        order_id = order.id
        order.delete()
        tasks = [
            (admin.notify_manager, (order_id,)),
            (admin.notify_manager_telegram, (order_id,)),
            (user_interaction.notify_user_order_new_sms, (order_id,)),
            (user_interaction.notify_user_order_new_mail, (order_id,)),
            (user_interaction.notify_user_order_collected, (order_id,)),
            (user_interaction.notify_user_order_delivered_shop, (order_id,)),
            (user_interaction.notify_user_order_delivered, (order_id,)),
            (user_interaction.notify_user_review_products, (order_id,)),
            (metrika.ym_upload_user, (user.id, order_id)),
            (metrika.ym_upload_order, (order_id,)),
        ]
        with mock.patch('shop.tasks.admin.send_mail') as admin_mail, \
                mock.patch('shop.tasks.admin.send_message') as telegram, \
                mock.patch('shop.tasks.user_interaction.send_mail') as user_mail, \
                mock.patch('shop.tasks.user_interaction.send_sms') as sms, \
                mock.patch('shop.tasks.metrika.urlopen') as upload:
            for task, args in tasks:
                with self.subTest(task.name):
                    result = task.apply(args)
                    self.assertEqual(result.status, 'SUCCESS')
                    self.assertIsNone(result.result)
        for sent in (admin_mail, telegram, user_mail, sms, upload):
            sent.assert_not_called()
