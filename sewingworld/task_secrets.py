"""
Tasks that get secrets as arguments: SMS codes, the SMS text (it carries the admin's login tokens) and the storefronts'
revalidation token. Staff read the records of tasks and of errors, so the secrets are hidden in both: in the text of
the arguments that a task's messages carry (hide_secret_arguments, see sewingworld/signals.py), and in the variables of
the frames that run or send such a task, which error reports show (TaskSecretsFilter).
"""
from celery import Task, current_app
from celery.app.task import Context
from celery.local import Proxy
from celery.utils.saferepr import saferepr

from django.views.debug import SafeExceptionReporterFilter
from django.views.decorators.debug import sensitive_variables

# The secret arguments of each task, by position and name
SECRET_ARGUMENTS = {
    "shop.tasks.send_phone_code": {1: "code"},
    "shop.tasks.send_password": {1: "password"},
    "shop.tasks.send_message": {1: "message"},
    "shop.tasks.revalidate_nextjs": {1: "token"},
}
HIDDEN = "********"


@sensitive_variables()  # the message body holds the secrets
def hide_secret_arguments(headers, body):
    """
    Hides the secrets of the task in the text of its arguments that the message headers carry, as Celery renders it.
    The headers are those published, so every record of the task shows the text hidden: the rows stored on publishing
    and by the worker, the worker's events, and the message of a retry, which is published again. The body keeps the
    arguments, and so does the task-sent event, which Celery makes before this signal: neither is a record staff read.
    Re-running a task from its record (rerun_task) is therefore refused for these tasks.
    """
    secrets = SECRET_ARGUMENTS.get(headers.get("task"))
    if secrets is None:
        return
    try:
        args, kwargs = body[0], body[1]  # protocol 2: args, kwargs and embed
        args = [HIDDEN if position in secrets else value for position, value in enumerate(args)]
        kwargs = {name: HIDDEN if name in secrets.values() else value for name, value in kwargs.items()}
    except (IndexError, KeyError, TypeError, AttributeError):
        headers["argsrepr"] = headers["kwargsrepr"] = HIDDEN  # a body of another shape: none of it is shown
        return
    maxlevels = current_app.conf.task_repr_maxlevels
    headers["argsrepr"] = saferepr(tuple(args), current_app.amqp.argsrepr_maxsize, maxlevels=maxlevels)
    headers["kwargsrepr"] = saferepr(kwargs, current_app.amqp.kwargsrepr_maxsize, maxlevels=maxlevels)


def carries_secrets(frame):
    """ Whether the frame, or one that called it, runs or sends a task that gets secrets """
    while frame is not None:
        try:
            if runs_secret_task(frame.f_locals):
                return True
        except Exception:
            return True  # a frame that can't be looked into shows nothing
        frame = frame.f_back
    return False


def runs_secret_task(variables):
    """
    Whether the variables of a frame hold a task getting secrets that it runs or sends. The types are checked without
    isinstance, which would evaluate a lazy object, such as a request.user that could not be read: failing again, it
    would fail the whole report.
    """
    # Celery's trace_task, which runs a task, holds the request with its name and arguments
    request = variables.get("task_request")
    if issubclass(type(request), Context) and getattr(request, "task", None) in SECRET_ARGUMENTS:
        return True
    # Task.delay, apply_async and retry send it as self, apply runs it at once
    return any(getattr(task_of(variables.get(name)), "name", None) in SECRET_ARGUMENTS for name in ("task", "self"))


def task_of(value):
    """ The task that a variable holds, itself or as Celery's proxy of it, which shared_task gives """
    if issubclass(type(value), Proxy):
        value = value._get_current_object()  # looked up in the registry of tasks
    return value if issubclass(type(value), Task) else None


class TaskSecretsFilter(SafeExceptionReporterFilter):
    """
    Error reports, the records of the errors app included, show no variable of the frames that run or send a task
    getting secrets: Celery's own frames hold its arguments, and @sensitive_variables covers only the frames that the
    decorated function calls, not those that call it.
    """
    def get_traceback_frame_variables(self, request, tb_frame):
        if self.is_active(request) and carries_secrets(tb_frame):
            return [(name, self.cleansed_substitute) for name in tb_frame.f_locals]
        return super().get_traceback_frame_variables(request, tb_frame)
