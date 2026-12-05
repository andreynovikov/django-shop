from django.core.management.base import BaseCommand, CommandError

from sewingworld.models import SiteProfile
from shop.health import describe
from shop.tasks.metrika import upload_statuses


class Command(BaseCommand):
    help = ('Tell the Yandex Metrika counters of the sites what the order statuses are, see shop/tasks/metrika.py. '
            'Run it once for a new counter, and again after the statuses change.')

    def add_arguments(self, parser):
        parser.add_argument('--site', type=int, action='append', help='only the counter of this site, by id; repeatable')

    def handle(self, *args, **options):
        profiles = SiteProfile.objects.filter(metrika_counter__isnull=False).select_related('site').order_by('site_id')
        if options['site']:
            profiles = profiles.filter(site_id__in=options['site'])
        if not profiles:
            raise CommandError('No site with a Metrika counter')
        failed = False
        for profile in profiles:
            try:
                upload_statuses(profile.metrika_counter)
            except Exception as e:
                failed = True
                self.stderr.write(f'{profile.site.domain}, counter {profile.metrika_counter}: {describe(e)}')
            else:
                self.stdout.write(f'{profile.site.domain}, counter {profile.metrika_counter}: uploaded')
        if failed:
            raise CommandError('Some counters did not take the statuses')
