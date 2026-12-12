import logging

from celery import states
from celery.signals import before_task_publish, task_received

from django.db import close_old_connections, connection

from django_celery_results.models import TaskResult

from . import error_notices  # noqa: F401, its receiver
from .task_secrets import hide_secret_arguments


logger = logging.getLogger("django")


# The heartbeat that check_health sends through each queue every two minutes (see shop/health.py) is monitoring
# itself, and would only crowd out the rows of the tasks
UNRECORDED_TASKS = {"shop.tasks.heartbeat"}


@before_task_publish.connect
def create_task_result_on_publish(sender=None, headers=None, body=None, **kwargs):
    if "task" not in headers:
        return
    hide_secret_arguments(headers, body)
    if headers["task"] in UNRECORDED_TASKS:
        return

    # Monitoring needs to see tasks while they are still waiting for a worker.
    TaskResult.objects.store_result(
        "application/json",
        "utf-8",
        headers["id"],
        None,
        states.PENDING,
        task_name=headers["task"],
        task_args=headers["argsrepr"],
        task_kwargs=headers["kwargsrepr"],
    )


@task_received.connect
def create_task_on_received(request, **kwargs):
    """
    Runs in the worker's main process, whose database connection neither requests nor Celery's task hooks (they run
    in the pool's processes) ever close or check. A connection dropped while the worker was idle, as the import
    worker is while its task runs, would fail this row and every one after it, until the worker restarts. So it is
    handled as Django handles one per request: replaced once older than CONN_MAX_AGE or broken, and checked before
    its next use (CONN_HEALTH_CHECKS).
    """
    if request.task_name in UNRECORDED_TASKS:
        return
    if not connection.in_atomic_block:  # a worker's never is; a test's may be
        close_old_connections()
    TaskResult.objects.store_result(
        request.content_type,
        "utf-8",
        request.task_id,
        None,
        states.RECEIVED,
        task_name=request.task_name,
        task_args=request.argsrepr,
        task_kwargs=request.kwargsrepr,
    )
