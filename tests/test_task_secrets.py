"""
Secrets that tasks get as arguments stay out of the records of the tasks and of their errors, which staff read: SMS
codes, the SMS text (it carries the admin's login tokens) and the storefronts' revalidation token, see
sewingworld/task_secrets.py. Tasks are published to the in-memory broker of the test settings and run as a worker runs
them. See settings.py on how to run.
"""
import base64
import json
import socket
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from celery import current_app
from celery.app.trace import build_tracer
from celery.signals import before_task_publish
from celery.utils.saferepr import saferepr

from django.core.management import CommandError, call_command
from django.contrib.sites.models import Site
from django.test import TestCase, override_settings
from django.utils.functional import SimpleLazyObject
from django.views.debug import ExceptionReporter

from django_celery_results.models import TaskResult
from errors.models import ErrorTrace

from integrations.unisender.unisender import Unisender
from sewingworld.signals import create_task_result_on_publish
from sewingworld.sms import send_sms
from sewingworld.task_secrets import HIDDEN
from shop.models import Contractor, Courier, Order, PosTerminal, ShopUser
from shop.tasks.integrations import create_modulpos_order, update_user_bonuses
from shop.tasks.user_interaction import send_email_confirmation, send_message, send_password, send_phone_code
from shop.tasks.workflow import revalidate_nextjs

PHONE = '+79161234567'
CODE = '908070'


class Published(TestCase):
    def setUp(self):
        self.published = []
        before_task_publish.connect(self.receive)
        self.addCleanup(before_task_publish.disconnect, self.receive)

    def receive(self, headers=None, body=None, **kwargs):
        # Connected after the project's receiver, so it gets what is published
        self.published.append((headers, body))

    def publish(self, task, *args, **kwargs):
        result = task.apply_async(args, kwargs)
        headers, body = self.published[-1]
        return headers, body, TaskResult.objects.get(task_id=result.id)


class PublishTests(Published):
    def test_codes_are_hidden_and_sent(self):
        for task in (send_phone_code, send_password):
            headers, body, record = self.publish(task, PHONE, CODE)
            self.assertEqual(headers['argsrepr'], f"('{PHONE}', '{HIDDEN}')", task.name)
            self.assertEqual(record.task_args, headers['argsrepr'], task.name)
            self.assertNotIn(CODE, record.task_args + record.task_kwargs, task.name)
            self.assertEqual(list(body[0]), [PHONE, CODE], task.name)  # the task gets the code

    def test_by_name(self):
        headers, body, record = self.publish(send_phone_code, phone=PHONE, code=CODE)
        self.assertEqual(headers['kwargsrepr'], f"{{'phone': '{PHONE}', 'code': '{HIDDEN}'}}")
        self.assertNotIn(CODE, record.task_kwargs)
        self.assertEqual(body[1], {'phone': PHONE, 'code': CODE})

    def test_sms_text_and_revalidation_token(self):
        _, _, record = self.publish(send_message, PHONE, f'Токен доступа: {CODE}')
        self.assertEqual(record.task_args, f"('{PHONE}', '{HIDDEN}')")
        _, body, record = self.publish(revalidate_nextjs, 'www.example.com', 'secret-token', {'tags': ['product-1']})
        self.assertEqual(record.task_args, f"('www.example.com', '{HIDDEN}', {{'tags': ['product-1']}})")
        self.assertEqual(body[0][1], 'secret-token')

    def test_other_tasks_show_their_arguments(self):
        headers, _, record = self.publish(send_email_confirmation, 1, 'buyer@example.com', 2)
        self.assertEqual(record.task_args, "(1, 'buyer@example.com', 2)")
        self.assertEqual(headers['argsrepr'], record.task_args)

    def test_body_of_another_shape_shows_none_of_it(self):
        headers = {'task': send_password.name, 'id': 'odd', 'argsrepr': f"('{PHONE}', '{CODE}')", 'kwargsrepr': '{}'}
        create_task_result_on_publish(headers=headers, body={'args': [PHONE, CODE]})
        record = TaskResult.objects.get(task_id='odd')
        self.assertEqual((record.task_args, record.task_kwargs), (HIDDEN, HIDDEN))


class FailureTests(TestCase):
    """ The errors app records a task that fails for good with the variables of its frames """
    def run_to_failure(self, task, *args):
        # As a worker runs the task after its retries, to the failure that it no longer retries
        ErrorTrace.objects.all().delete()
        task = task.app.tasks[task.name]  # the task itself, not the proxy of it that the module has
        tracer = build_tracer(task.name, task, app=task.app)
        tracer('failed', args, {}, {'id': 'failed', 'task': task.name, 'retries': task.max_retries})
        trace = ErrorTrace.objects.get()
        self.assertEqual(trace.context['task_id'], 'failed')
        return trace

    def test_secrets_are_not_in_the_frames(self):
        for task in (send_phone_code, send_password, send_message):
            with self.subTest(task=task.name), mock.patch('shop.tasks.user_interaction.send_sms', side_effect=RuntimeError('gateway down')):
                trace = self.run_to_failure(task, PHONE, CODE)
                frames = {frame['function']: dict(frame['vars']) for frame in trace.frames}
                self.assertIn('trace_task', frames)  # Celery's frame, which holds the arguments
                self.assertNotIn(CODE, json.dumps(trace.frames) + trace.traceback + trace.message)

    def test_other_tasks_keep_their_variables(self):
        user = ShopUser.objects.create(phone=PHONE, email='buyer@example.com')
        trace = self.run_to_failure(send_email_confirmation, user.id, 'buyer@example.com', 0)  # no such site
        variables = {name: value for frame in trace.frames for name, value in frame['vars']}
        self.assertEqual(variables['email'], "'buyer@example.com'")


class ReportTests(TestCase):
    def variables(self, exception):
        frames = ExceptionReporter(None, type(exception), exception, exception.__traceback__).get_traceback_frames()
        return {frame['function']: dict(frame['vars']) for frame in frames}

    def test_frames_that_send_them(self):
        # Such as when the broker can't be reached
        with mock.patch.object(type(send_password.app), 'send_task', side_effect=ConnectionError('broker down')):
            try:
                send_password.delay(PHONE, CODE)
            except ConnectionError as error:
                exception = error
        variables = self.variables(exception)
        self.assertIn('apply_async', variables)
        self.assertNotIn(CODE, repr(variables))

    def test_frames_that_hold_them(self):
        def send(task, code):
            raise ConnectionError('broker down')

        try:
            send(send_email_confirmation, 'buyer@example.com')
        except ConnectionError as error:
            self.assertEqual(self.variables(error)['send']['code'], 'buyer@example.com')
        # Then this frame holds the task too, which hides the frames it calls
        for task in (send_password, send_password.app.tasks[send_password.name]):  # a proxy of the task or itself
            try:
                send(task, CODE)
            except ConnectionError as error:
                variables = self.variables(error)
            self.assertNotIn(CODE, repr(variables['send']))

    def test_lazy_values_are_not_evaluated(self):
        # Such as request.user when the session can't be read: evaluated again, it would fail the whole report
        def unreadable():
            raise RuntimeError('canceling statement due to lock timeout')

        user = SimpleLazyObject(unreadable)
        try:
            bool(user)
        except RuntimeError as error:
            exception = error
        frames = ExceptionReporter(None, type(exception), exception, exception.__traceback__).get_traceback_frames()
        self.assertIn('_setup', [frame['function'] for frame in frames])  # the lazy object's own frames are reported


class OutboundCallTests(TestCase):
    """
    Calls to other services that fail on the way, as in a stall: the frames of urllib, http.client and urllib3 below
    them hold what they send, the keys among it, and so do the frames of the functions that build the request
    """
    def setUp(self):
        self.enterContext(mock.patch('socket.getaddrinfo', side_effect=socket.gaierror(-3, 'no network')))

    def assertHidden(self, call, *secrets):
        try:
            call()
        except OSError as error:  # reported here: assertRaises clears the frames' variables when it ends
            frames = ExceptionReporter(None, type(error), error, error.__traceback__).get_traceback_frames()
        else:
            self.fail('The call went through')
        frames = [frame for frame in frames if frame.get('filename') != __file__]  # this test's own hold the secrets
        self.assertIn('create_connection', [frame.get('function') for frame in frames])  # the library's frames are reported
        variables = repr([frame.get('vars') for frame in frames])
        for secret in secrets:
            self.assertNotIn(secret, variables)

    @override_settings(SMSRU_KEY='smsru-secret')
    def test_sms_key_and_text(self):
        # As the order notifications send it, through no task that gets secrets
        with mock.patch('sewingworld.sms.config', SimpleNamespace(sw_sms_provider='smsru')):
            self.assertHidden(lambda: send_sms(PHONE, f'Код подтверждения: {CODE}'), 'smsru-secret', CODE)

    def test_unisender_key(self):
        self.assertHidden(lambda: Unisender(api_key='unisender-secret').run('sendEmail', {'email': 'buyer@example.com'}),
                          'unisender-secret')

    def test_modulpos_credentials(self):
        seller = Contractor.objects.create(code='s', name='Продавец', modulkassa_login='login', modulkassa_password='modulpos-secret')
        courier = Courier.objects.create(name='Курьер', pos_terminal=PosTerminal.objects.create(id='t1', seller=seller))
        order = Order.objects.create(user=ShopUser.objects.create(phone=PHONE), site=Site.objects.get_current())
        Order.objects.filter(pk=order.pk).update(courier=courier)
        token = base64.standard_b64encode(b'login:modulpos-secret').decode()
        self.assertHidden(lambda: create_modulpos_order.run(order.pk), 'modulpos-secret', token)

    def test_disk_token_of_the_bonus_import(self):
        with mock.patch('shop.tasks.integrations.config', SimpleNamespace(sw_bonuses_ydisk_token='disk-secret')):
            self.assertHidden(lambda: update_user_bonuses.run(), 'disk-secret')


class RerunTests(Published):
    def test_task_runs_again_with_the_arguments_of_its_record(self):
        task, args, kwargs = send_email_confirmation, (0, 'buyer@example.com', 2), {'phone_verified': True}
        headers, _, record = self.publish(task, *args, **kwargs)
        for state in ('PENDING', 'SUCCESS'):
            if state == 'SUCCESS':  # the row as the worker stores it, the arguments JSON-encoded once more
                build_tracer(task.name, task, app=task.app)(record.task_id, args, kwargs, headers)
                record.refresh_from_db()
            self.assertEqual(record.status, state)
            with mock.patch.object(task, 'delay') as delay:
                call_command('rerun_task', record.task_id, stdout=StringIO())
            delay.assert_called_once_with(*args, **kwargs)

    def test_records_with_arguments_cut_short_are_not_run_again(self):
        """ Celery cuts a long or deep repr of the arguments, which would read as other arguments """
        amqp, task = current_app.amqp, send_email_confirmation
        for name, args in (
            ('long', (0, 'x' * amqp.argsrepr_maxsize, 2)),
            ('deep', ({'a': {'b': {'c': {'d': 1}}}}, 'buyer@example.com', 2)),
        ):
            argsrepr = saferepr(args, amqp.argsrepr_maxsize, maxlevels=current_app.conf.task_repr_maxlevels)
            self.assertIn('...', argsrepr)
            for task_args in (argsrepr, json.dumps(argsrepr)):  # waiting, and as the worker stores it
                with self.subTest(name, stored=task_args[:1]):
                    TaskResult.objects.update_or_create(task_id='cut', defaults={
                        'task_name': task.name, 'task_args': task_args, 'task_kwargs': '{}'})
                    with mock.patch.object(task, 'delay') as delay, self.assertRaisesMessage(CommandError, 'cut short'):
                        call_command('rerun_task', 'cut')
                    delay.assert_not_called()

    def test_tasks_with_secrets_are_not_run_again(self):
        # Their records hold the stars instead of the secrets
        TaskResult.objects.create(task_id='sent', task_name=send_password.name, task_args=f"('{PHONE}', '{HIDDEN}')")
        with mock.patch.object(send_password, 'delay') as delay, self.assertRaises(CommandError):
            call_command('rerun_task', 'sent')
        delay.assert_not_called()
