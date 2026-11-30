"""
The services that the shop exchanges orders, stocks, payments and mail with: the marketplaces Ozon (ozon), Sber
(sber), Wildberries (wb) and Yandex.Market (ym), YooKassa (yookassa), Unisender (unisender) and the retired bonuses of
1C-Rarus (rarus). Their callbacks are served under /integrations/<name>/.
"""
from celery import shared_task


def _forward(task):
    def forward(*args, **kwargs):
        return task.apply_async(args, kwargs).id
    forward.__name__ = f'forward_{task.__name__}'
    return forward


def forward_former_names(tasks):
    """
    Registers the former names of tasks, {name: task}, as tasks that queue the task under its current name with the
    same arguments: the beat schedule's entries, retries and messages with a countdown queued under a former name
    still reach it. A task forwarded so starts its retries anew.
    """
    for name, task in tasks.items():
        shared_task(name=name, ignore_result=True)(_forward(task))


def former_names(prefix, *tasks):
    """ {'<prefix>.<function>': task} of the tasks, for forward_former_names() """
    return {f'{prefix}.{task.name.rsplit(".", 1)[1]}': task for task in tasks}
