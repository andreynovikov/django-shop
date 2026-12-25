"""
Puts the tasks of the price watches («Хочу дешевле») into beat's schedule: the check of prices, whose SMS go out in the
daytime, and the nightly removal of the watches that are over.
"""
from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone

EVERY_DAY = {'day_of_week': '*', 'day_of_month': '*', 'month_of_year': '*', 'timezone': 'Europe/Moscow'}
TASKS = [
    {
        'task': 'shop.tasks.check_price_watches',
        'name': 'Уведомления о снижении цен («Хочу дешевле»)',
        'crontab': {'minute': '0', 'hour': '9-20'},
        # A run that waits longer for a worker is dropped, the next one tells the same: the last mustn't wait for the night
        'expire_seconds': 30 * 60,
    },
    {
        'task': 'shop.tasks.remove_outdated_price_watches',
        'name': 'Чистка запросов «Хочу дешевле»',
        'crontab': {'minute': '15', 'hour': '4'},
        'expire_seconds': None,
    },
]
# Not before the deploy that migrates has restarted the workers, which wouldn't know the tasks until then
FIRST_RUN = timedelta(hours=1)


def touch(apps):
    """ beat reloads its schedule when this changes, as django_celery_beat's own saves do """
    apps.get_model('django_celery_beat', 'PeriodicTasks').objects.update_or_create(ident=1, defaults={'last_update': timezone.now()})


def schedule(apps, schema_editor):
    CrontabSchedule = apps.get_model('django_celery_beat', 'CrontabSchedule')
    PeriodicTask = apps.get_model('django_celery_beat', 'PeriodicTask')
    for entry in TASKS:
        if PeriodicTask.objects.filter(models.Q(task=entry['task']) | models.Q(name=entry['name'])).exists():
            continue
        times = {**EVERY_DAY, **entry['crontab']}
        crontab = CrontabSchedule.objects.filter(**times).order_by('pk').first() or CrontabSchedule.objects.create(**times)
        PeriodicTask.objects.create(name=entry['name'], task=entry['task'], crontab=crontab,
                                    expire_seconds=entry['expire_seconds'], start_time=timezone.now() + FIRST_RUN)
    touch(apps)


def unschedule(apps, schema_editor):
    apps.get_model('django_celery_beat', 'PeriodicTask').objects.filter(task__in=[entry['task'] for entry in TASKS]).delete()
    touch(apps)


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0319_price_watch'),
        ('django_celery_beat', '0019_alter_periodictasks_options'),
    ]

    operations = [
        migrations.RunPython(schedule, unschedule),
    ]
