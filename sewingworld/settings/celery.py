CELERY_TASK_DEFAULT_QUEUE = 'default'
# The queues of tasks that don't go to the default one, by task name: the workers' queues are shop.health.QUEUES. A
# queue given when a task is sent wins over its route: the queue of a beat schedule entry (django_celery_beat's
# PeriodicTask.queue, which is best left empty for the tasks listed here), the heartbeats of shop/health.py, and
# import1c, which goes to the queue of the update_1c_stocks that downloaded its file.
_TASK_QUEUES = {
    'priority': [
        'integrations.yookassa.tasks.record_payment',
        'shop.tasks.notify_alerts',
        'shop.tasks.notify_health',
        'shop.tasks.notify_manager',
        'shop.tasks.notify_manager_sms',
        'shop.tasks.notify_manager_telegram',
        'shop.tasks.notify_price_watch_telegram',
        'shop.tasks.notify_staff',
        'shop.tasks.notify_user_order_new_sms',
        'shop.tasks.post_update_products',
        'shop.tasks.send_email_confirmation',
        'shop.tasks.send_message',
        'shop.tasks.send_password',
        'shop.tasks.send_phone_code',
        'shop.tasks.update_order',
    ],
    # Every task of the marketplace apps and CDEK's (tests/test_task_routes.py), off default, whose two slots carry
    # customer mail
    'integrations': [
        'integrations.cdek.tasks.alert_order',
        'integrations.cdek.tasks.attach_shipment',
        'integrations.cdek.tasks.ensure_webhooks',
        'integrations.cdek.tasks.fetch_receipt',
        'integrations.cdek.tasks.follow_shipment',
        'integrations.cdek.tasks.record_payout',
        'integrations.cdek.tasks.register_collected',
        'integrations.cdek.tasks.register_shipment',
        'integrations.cdek.tasks.sync_open_shipments',
        'integrations.cdek.tasks.sync_payouts',
        'integrations.cdek.tasks.sync_shipment',
        'integrations.cdek.tasks.update_shipping_alert',
        'integrations.ozon.tasks.get_integration_unfulfilled_orders',
        'integrations.ozon.tasks.get_unfulfilled_orders',
        'integrations.ozon.tasks.mail_detached_products',
        'integrations.ozon.tasks.notify_marked_stocks',
        'integrations.ozon.tasks.notify_product_stocks',
        'integrations.ozon.tasks.sync_integration_posting',
        'integrations.wb.tasks.get_detached_orders',
        'integrations.wb.tasks.get_integration_detached_orders',
        'integrations.wb.tasks.get_integration_new_orders',
        'integrations.wb.tasks.get_integration_order_statuses',
        'integrations.wb.tasks.get_new_orders',
        'integrations.wb.tasks.get_order_statuses',
        'integrations.wb.tasks.notify_integration_stocks',
        'integrations.wb.tasks.notify_marked_stocks',
        'integrations.wb.tasks.notify_product_stocks',
        'integrations.wb.tasks.zero_out_stocks',
        'integrations.ym.tasks.get_integration_orders',
        'integrations.ym.tasks.get_orders',
        'integrations.ym.tasks.notify_integration_stocks',
        'integrations.ym.tasks.notify_marked_stocks',
        'integrations.ym.tasks.notify_order_status',
        'integrations.ym.tasks.notify_product_stocks',
        'integrations.ym.tasks.sync_integration_order',
        'shop.tasks.create_modulpos_order',
        'shop.tasks.delete_modulpos_order',
        'shop.tasks.update_ip_cities',
        'shop.tasks.ym_upload_order',
        'shop.tasks.ym_upload_user',
    ],
    'revalidation': [
        'shop.tasks.post_update_product',
        'shop.tasks.revalidate_nextjs',
        'shop.tasks.update_search_index',
    ],
    # Its worker finishes its task before a deploy restarts it, see "The import worker" in deploy/README.md
    'import': [
        'shop.tasks.count_stocks',
        'shop.tasks.import1c',
        'shop.tasks.update_1c_stocks',
    ],
}
CELERY_TASK_ROUTES = {task: {'queue': queue} for queue, tasks in _TASK_QUEUES.items() for task in tasks}
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_BROKER_TRANSPORT_OPTIONS = {
    # 'sep': ':',
    # 'queue_order_strategy': 'priority',
    # Redis hands a task that no worker has acknowledged to another one after this long, so it has to outlast
    # the longest countdown or ETA: order mail waits up to seven days for a confirmed address, review requests a week.
    'visibility_timeout': 691200  # 8 days
}
# CELERY_SEND_EVENTS = True
# CELERY_TASK_SEND_SENT_EVENT = True
# CELERY_ACKS_LATE = True
# CELERY_TASK_DEFAULT_PRIORITY = 4
# CELERYD_PREFETCH_MULTIPLIER = 1

CELERY_RESULT_BACKEND = 'django-db'
CELERY_RESULT_EXPIRES = 691200  # 8 days
CELERY_RESULT_EXTENDED = True
