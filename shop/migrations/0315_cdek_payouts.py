"""
The cash on delivery that CDEK paid out (integrations/cdek/payouts.py), and in beat's schedule the task that reads it.
"""
import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone

TASK = 'integrations.cdek.tasks.sync_payouts'
NAME = 'СДЭК: выплаты наложенного платежа'
EVERY, PERIOD = 6, 'hours'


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
    PeriodicTask.objects.create(name=NAME, task=TASK, interval=interval)
    touch(apps)


def unschedule(apps, schema_editor):
    apps.get_model('django_celery_beat', 'PeriodicTask').objects.filter(task=TASK).delete()
    touch(apps)


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0313_cdek_registration"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.CreateModel(
            name="CdekPayout",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "cdek_number",
                    models.CharField(
                        db_index=True, max_length=30, verbose_name="номер СДЭК"
                    ),
                ),
                ("registry_number", models.BigIntegerField(verbose_name="реестр")),
                (
                    "payment_date",
                    models.DateField(db_index=True, verbose_name="дата выплаты"),
                ),
                (
                    "payment_order_number",
                    models.CharField(
                        blank=True, max_length=50, verbose_name="платёжное поручение"
                    ),
                ),
                (
                    "payment_sum",
                    models.DecimalField(
                        decimal_places=2,
                        max_digits=10,
                        verbose_name="получено с покупателя",
                    ),
                ),
                (
                    "transfer_sum",
                    models.DecimalField(
                        decimal_places=2, max_digits=10, verbose_name="к выплате"
                    ),
                ),
                (
                    "applied",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="учтена в заказе"
                    ),
                ),
                (
                    "created",
                    models.DateTimeField(auto_now_add=True, verbose_name="загружена"),
                ),
                (
                    "account",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="payouts",
                        to="shop.cdekaccount",
                        verbose_name="аккаунт",
                    ),
                ),
                (
                    "order",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="cdek_payouts",
                        to="shop.order",
                        verbose_name="заказ",
                    ),
                ),
            ],
            options={
                "verbose_name": "выплата СДЭК",
                "verbose_name_plural": "выплаты СДЭК",
                "ordering": ["-payment_date", "-id"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("account", "registry_number", "cdek_number"),
                        name="shop_cdekpayout_once",
                    )
                ],
            },
        ),
        migrations.RunPython(schedule, unschedule),
    ]
