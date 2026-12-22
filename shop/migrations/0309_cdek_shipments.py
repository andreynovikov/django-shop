"""
CDEK's accounts of the sellers and the shipments of orders (integrations/cdek), the delivery "СДЭК", and the CDEK
tasks in beat's schedule: the poll of the shipments on their way and the renewal of the webhooks.
"""
import django.db.models.deletion
import shop.models.shipment
from django.db import migrations, models
from django.utils import timezone

# task: (name, every, period) of its entry in the schedule
SCHEDULE = {
    'integrations.cdek.tasks.sync_open_shipments': ('СДЭК: опрос статусов отправлений', 30, 'minutes'),
    'integrations.cdek.tasks.ensure_webhooks': ('СДЭК: подписка на уведомления о статусах', 6, 'hours'),
}


def touch(apps):
    """ beat reloads its schedule when this changes, as django_celery_beat's own saves do """
    apps.get_model('django_celery_beat', 'PeriodicTasks').objects.update_or_create(ident=1, defaults={'last_update': timezone.now()})


def schedule(apps, schema_editor):
    IntervalSchedule = apps.get_model('django_celery_beat', 'IntervalSchedule')
    PeriodicTask = apps.get_model('django_celery_beat', 'PeriodicTask')
    for task, (name, every, period) in SCHEDULE.items():
        if PeriodicTask.objects.filter(models.Q(task=task) | models.Q(name=name)).exists():
            continue
        interval = IntervalSchedule.objects.filter(every=every, period=period).order_by('pk').first()
        if interval is None:
            interval = IntervalSchedule.objects.create(every=every, period=period)
        PeriodicTask.objects.create(name=name, task=task, interval=interval)
    touch(apps)


def unschedule(apps, schema_editor):
    apps.get_model('django_celery_beat', 'PeriodicTask').objects.filter(task__in=SCHEDULE).delete()
    touch(apps)


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0308_order_search_trigram_indexes"),
        ("django_celery_beat", "0019_alter_periodictasks_options"),
    ]

    operations = [
        migrations.AlterField(
            model_name="order",
            name="delivery",
            field=models.SmallIntegerField(
                choices=[
                    (99, "уточняется"),
                    (1, "курьер"),
                    (2, "консультант"),
                    (3, "получу сам в магазине"),
                    (4, "транспортная компания"),
                    (12, "СДЭК"),
                    (8, "почта России"),
                    (9, "OZON"),
                    (5, "PickPoint"),
                    (10, "Интеграл"),
                    (11, "Boxberry"),
                    (6, "Яндекс.Доставка"),
                    (7, "транзит"),
                    (98, "экспресс"),
                ],
                db_index=True,
                default=99,
                verbose_name="доставка",
            ),
        ),
        migrations.CreateModel(
            name="CdekAccount",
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
                ("enabled", models.BooleanField(default=False, verbose_name="включён")),
                (
                    "test",
                    models.BooleanField(
                        default=False,
                        help_text="api.edu.cdek.ru: заказы в ней не исполняются, офисы и цены отличаются от настоящих",
                        verbose_name="тестовая среда",
                    ),
                ),
                (
                    "client_id",
                    models.CharField(
                        max_length=100, verbose_name="идентификатор (Account)"
                    ),
                ),
                (
                    "client_secret",
                    models.CharField(
                        max_length=255, verbose_name="секретный ключ (Secure password)"
                    ),
                ),
                (
                    "webhook_token",
                    models.CharField(
                        default=shop.models.shipment.webhook_token,
                        editable=False,
                        max_length=64,
                        unique=True,
                    ),
                ),
                (
                    "seller",
                    models.OneToOneField(
                        limit_choices_to={"is_seller": True},
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="cdek_account",
                        to="shop.contractor",
                        verbose_name="продавец",
                    ),
                ),
            ],
            options={
                "verbose_name": "аккаунт СДЭК",
                "verbose_name_plural": "аккаунты СДЭК",
            },
        ),
        migrations.CreateModel(
            name="Shipment",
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
                    "origin",
                    models.CharField(
                        choices=[("attached", "введён вручную")],
                        max_length=20,
                        verbose_name="источник",
                    ),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("registered", "зарегистрирован"),
                            ("failed", "ошибка"),
                            ("cancelled", "отменён"),
                        ],
                        default="registered",
                        max_length=20,
                        verbose_name="состояние",
                    ),
                ),
                (
                    "uuid",
                    models.UUIDField(
                        blank=True, null=True, verbose_name="идентификатор в СДЭК"
                    ),
                ),
                (
                    "cdek_number",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        max_length=30,
                        verbose_name="номер СДЭК",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        blank=True, max_length=50, verbose_name="статус в СДЭК"
                    ),
                ),
                (
                    "status_at",
                    models.DateTimeField(
                        blank=True, null=True, verbose_name="время статуса"
                    ),
                ),
                (
                    "created",
                    models.DateTimeField(auto_now_add=True, verbose_name="создан"),
                ),
                (
                    "updated",
                    models.DateTimeField(auto_now=True, verbose_name="изменён"),
                ),
                (
                    "account",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="shipments",
                        to="shop.cdekaccount",
                        verbose_name="аккаунт",
                    ),
                ),
                (
                    "order",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="shipments",
                        to="shop.order",
                        verbose_name="заказ",
                    ),
                ),
            ],
            options={
                "verbose_name": "отправление СДЭК",
                "verbose_name_plural": "отправления СДЭК",
                "ordering": ["-id"],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("state", "cancelled"), _negated=True),
                        fields=("order",),
                        name="shop_shipment_one_per_order",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("state", "cancelled"), _negated=True),
                        fields=("uuid",),
                        name="shop_shipment_uuid_unique",
                    ),
                ],
            },
        ),
        migrations.RunPython(schedule, unschedule),
    ]
