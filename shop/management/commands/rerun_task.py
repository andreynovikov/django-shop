import ast
import json
from importlib import import_module

from celery import current_app
from django.core.management.base import BaseCommand, CommandError
from django_celery_results.models import TaskResult

from sewingworld.task_secrets import SECRET_ARGUMENTS


def rerun_task_by_id(task_id):
    # 1. Fetch the logged task result from the database
    task_log = TaskResult.objects.get(task_id=task_id)
    if task_log.task_name in SECRET_ARGUMENTS:
        # Its record has the secrets hidden, see sewingworld/task_secrets.py: it would run with the stars instead
        raise CommandError(f'{task_log.task_name} {task_id} gets secrets, which its record does not keep, and can\'t be rerun')

    # 2. Find the task by its name: importing the module its name starts with registers it, as shop.tasks registers
    #    those of its bundles
    import_module(task_log.task_name.rsplit('.', 1)[0])
    celery_task = current_app.tasks[task_log.task_name]

    # 3. Parse args and kwargs
    amqp = current_app.amqp
    try:
        args = parse_arguments(task_log.task_args, [], amqp.argsrepr_maxsize)
        kwargs = parse_arguments(task_log.task_kwargs, {}, amqp.kwargsrepr_maxsize)
    except ValueError:
        raise CommandError(f'{task_log.task_name} {task_id}: its record has the arguments cut short or unreadable, '
                           'and the task can\'t be rerun with them') from None
    if not isinstance(args, (list, tuple)) or not isinstance(kwargs, dict):
        raise CommandError(f'{task_log.task_name} {task_id}: its record has no arguments a task takes')

    # 4. Trigger the task again
    new_task = celery_task.delay(*args, **kwargs)
    return new_task.id


def parse_arguments(text, empty, maxsize):
    """
    The record has the arguments as Celery renders them, a repr of Python literals, which the result backend stores
    JSON-encoded once more; the row of a task still waiting has it as it is, see sewingworld/signals.py. Celery cuts
    a repr that reaches maxsize, and one nested deeper than task_repr_maxlevels, marking the cut with '...', which
    would read as a shorter string or an Ellipsis: such a record raises ValueError, as one that doesn't read does.
    """
    if not text:
        return empty
    try:
        value = json.loads(text)
    except ValueError:
        value = text
    if isinstance(value, str):
        value = value.strip()
        if len(value) >= maxsize:
            raise ValueError('cut at the length Celery renders')
        try:
            # ast.literal_eval safely parses Python literals like tuples without executing code
            value = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            value = json.loads(value)
    if holds_ellipsis(value):
        raise ValueError('cut at the depth Celery renders')
    return value


def holds_ellipsis(value):
    if value is Ellipsis:
        return True
    if isinstance(value, dict):
        return any(holds_ellipsis(key) or holds_ellipsis(item) for key, item in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(holds_ellipsis(item) for item in value)
    return False


class Command(BaseCommand):
    help = 'Rerun celery task'

    def add_arguments(self, parser):
        parser.add_argument('task', nargs='+', type=str)

    def handle(self, *args, **options):
        for task_id in options['task']:
            rerun_task_by_id(task_id)
            self.stdout.write('Successfully rerun task %s' % task_id)
