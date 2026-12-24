"""
Puts the task that downloads the database of cities by IP address (shop/ip_cities.py) into beat's schedule.
"""
from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone

TASK = 'shop.tasks.update_ip_cities'
NAME = 'Обновление базы городов по IP-адресам'
EVERY, PERIOD = 7, 'days'
# A start time makes beat run the task then, and not a whole period later; by that time the deploy that migrates has
# restarted the workers, which wouldn't know the task before
FIRST_RUN = timedelta(hours=1)


def touch(apps):
    """ beat reloads its schedule when this changes, as django_celery_beat's own saves do """
    apps.get_model('django_celery_beat', 'PeriodicTasks').objects.update_or_create(ident=1, defaults={'last_update': timezone.now()})


def schedule(apps, schema_editor):
    IntervalSchedule = apps.get_model('django_celery_beat', 'IntervalSchedule')
    PeriodicTask = apps.get_model('django_celery_beat', 'PeriodicTask')
    if PeriodicTask.objects.filter(models.Q(task=TASK) | models.Q(name=NAME)).exists():
        return
    interval = IntervalSchedule.objects.filter(every=EVERY, period=PERIOD).order_by('pk').first()
    if interval is None:
        interval = IntervalSchedule.objects.create(every=EVERY, period=PERIOD)
    PeriodicTask.objects.create(name=NAME, task=TASK, interval=interval, start_time=timezone.now() + FIRST_RUN)
    touch(apps)


def unschedule(apps, schema_editor):
    apps.get_model('django_celery_beat', 'PeriodicTask').objects.filter(task=TASK).delete()
    touch(apps)


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0317_search_query_stats'),
        ('django_celery_beat', '0019_alter_periodictasks_options'),
    ]

    operations = [
        migrations.RunPython(schedule, unschedule),
    ]
