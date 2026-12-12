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
    args = parse_arguments(task_log.task_args, [])
    kwargs = parse_arguments(task_log.task_kwargs, {})

    # 4. Trigger the task again
    new_task = celery_task.delay(*args, **kwargs)
    return new_task.id


def parse_arguments(text, empty):
    """
    The record has the arguments as Celery renders them, a repr of Python literals, which the result backend stores
    JSON-encoded once more; the row of a task still waiting has it as it is, see sewingworld/signals.py
    """
    if not text:
        return empty
    try:
        value = json.loads(text)
    except ValueError:
        value = text
    if isinstance(value, str):
        value = value.strip()
        try:
            # ast.literal_eval safely parses Python literals like tuples without executing code
            value = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            value = json.loads(value)
    return value


class Command(BaseCommand):
    help = 'Rerun celery task'

    def add_arguments(self, parser):
        parser.add_argument('task', nargs='+', type=str)

    def handle(self, *args, **options):
        for task_id in options['task']:
            rerun_task_by_id(task_id)
            self.stdout.write('Successfully rerun task %s' % task_id)
