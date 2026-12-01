"""
Orders that left the "sent" status but still have a document on their courier's ModulPOS terminal: delete_modulpos_order
failed for them, mostly when nothing was sold on the terminal. This takes them off the terminal as the task does
(remove_modulpos_order(), saving the fiscal receipt of a sale) and forgets the document ids that the terminal no longer
has. Unlike the task it only reports ModulPOS's other errors, without making the orders problems or retrying.

It lists the orders without contacting ModulPOS unless --apply is given; --limit and order ids try it on a few first.
"""
from django.core.management.base import BaseCommand

from shop.models import Order
from shop.tasks.integrations import ModulPOSError, remove_modulpos_order


def left_on_terminals():
    return (Order.objects.exclude(status=Order.STATUS_SENT).exclude(hidden_tracking_number='')
            .filter(courier__pos_terminal__isnull=False).select_related('courier__pos_terminal__seller').order_by('id'))


class Command(BaseCommand):
    help = 'Takes orders that are no longer sent off ModulPOS terminals. Lists them only, unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('orders', nargs='*', type=int, help='only these orders')
        parser.add_argument('--limit', type=int, help='at most this many orders, the oldest first')
        parser.add_argument('--apply', action='store_true', help='contact ModulPOS and make the changes')

    def handle(self, *args, orders=(), limit=None, apply=False, **options):
        queryset = left_on_terminals()
        if orders:
            queryset = queryset.filter(id__in=orders)
        if limit:
            queryset = queryset[:limit]

        counts = {'removed': 0, 'gone': 0, 'failed': 0}
        for order in queryset:
            terminal = order.courier.pos_terminal
            line = f'{order.id} {order.created:%Y-%m-%d} {order.get_status_display()}, terminal {terminal.id}'
            if not apply:
                self.stdout.write(line)
                continue
            try:
                found = remove_modulpos_order(order)
            except ModulPOSError as e:
                counts['failed'] += 1
                self.stdout.write(f'{line}: ModulPOS answered {e.status} {e.message}, left as it is')
            except OSError as e:
                # Not ModulPOS's answer: the rest would most likely fail the same way
                self.stderr.write(f'{line}: {e!r}, stopped')
                break
            else:
                counts['removed' if found else 'gone'] += 1
                self.stdout.write(f'{line}: {"taken off the terminal" if found else "not on the terminal"}')

        if not apply:
            self.stdout.write(f'{queryset.count()} orders; run with --apply to take them off the terminals')
        else:
            self.stdout.write(f'Taken off the terminals {counts["removed"]}, no longer on them {counts["gone"]}, '
                              f'failed {counts["failed"]}. The document ids are forgotten through update_order.')
