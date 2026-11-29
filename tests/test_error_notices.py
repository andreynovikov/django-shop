"""
Server errors posted to the alerts channel, see sewingworld/error_notices.py. See settings.py on how to run.
"""
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase

from constance.test import override_config
from errors.models import Error, ErrorTrace
from errors.recorder import record

MOSCOW = ZoneInfo('Europe/Moscow')


class ErrorNoticeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.delay = self.enterContext(mock.patch('shop.tasks.admin.notify_alerts.delay'))

    def occur(self, message='boom', name='ValueError', at=None):
        with self.captureOnCommitCallbacks(execute=True):
            if at is None:
                return record('task', 'shop.tasks.import1c', name, message, location='shop/tasks/stocks.py in import1c')
            with mock.patch('django.utils.timezone.now', return_value=at):
                return record('task', 'shop.tasks.import1c', name, message, location='shop/tasks/stocks.py in import1c')

    def posted(self):
        return [call.args[0] for call in self.delay.call_args_list]

    def test_new_error_is_posted_once(self):
        error = self.occur()
        self.occur()
        self.assertEqual(len(self.posted()), 1)
        text = self.posted()[0]
        self.assertTrue(text.startswith('<b>Новая ошибка сервера</b>\nValueError в shop.tasks.import1c\n'))
        self.assertIn('<code>shop/tasks/stocks.py in import1c</code>', text)
        self.assertIn('<pre>boom</pre>', text)
        self.assertTrue(text.endswith(f'https://admin.sewing-world.ru/admin/errors/error/{error.pk}/change/'))

    def test_another_error_is_posted_too(self):
        self.occur()
        self.occur(name='KeyError')
        self.assertEqual(len(self.posted()), 2)

    @override_config(sw_error_daily_threshold=3)
    def test_error_reaching_the_threshold_is_posted_once_a_day(self):
        for _ in range(5):
            self.occur()
        self.assertEqual(len(self.posted()), 2)
        self.assertTrue(self.posted()[1].startswith('<b>Ошибка сервера повторилась 3 раз за сегодня</b>'))
        self.assertEqual(Error.objects.get().count, 5)

    @override_config(sw_error_daily_threshold=2)
    def test_days_are_counted_apart_in_moscow_time(self):
        self.occur(at=datetime(2026, 11, 29, 20, 0, tzinfo=MOSCOW))  # new
        self.occur(at=datetime(2026, 11, 29, 23, 59, tzinfo=MOSCOW))  # the second that day
        self.occur(at=datetime(2026, 11, 30, 0, 1, tzinfo=MOSCOW))  # the first of the next one
        self.assertEqual(len(self.posted()), 2)
        self.occur(at=datetime(2026, 11, 30, 9, 0, tzinfo=MOSCOW))
        self.assertEqual(len(self.posted()), 3)

    @override_config(sw_error_daily_threshold=0)
    def test_zero_threshold_posts_new_errors_only(self):
        for _ in range(60):
            self.occur()
        self.assertEqual(len(self.posted()), 1)

    def test_text_is_escaped_and_cut(self):
        self.occur(message='<b>' + 'x' * 1000)
        text = self.posted()[0]
        self.assertIn('<pre>&lt;b&gt;xxx', text)
        self.assertIn('…</pre>', text)
        self.assertLess(len(text), 800)

    def test_counting_failure_never_loses_the_record(self):
        with mock.patch('sewingworld.error_notices.cache.incr', side_effect=ConnectionError), \
                self.assertLogs('sewingworld', 'ERROR'):
            self.occur()
        self.assertEqual(ErrorTrace.objects.count(), 1)
        self.assertEqual(self.posted(), [])

    def test_nothing_is_posted_when_the_record_rolls_back(self):
        try:
            with self.captureOnCommitCallbacks(execute=True):
                with mock.patch('errors.recorder.ErrorTrace.objects.filter', side_effect=RuntimeError):
                    record('task', 'shop.tasks.import1c', 'ValueError', 'boom')
        except RuntimeError:
            pass
        self.assertEqual(self.posted(), [])
