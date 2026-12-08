"""
Drops the column of Product.market, which 0295 removed from the model, now that no worker of the code that selected it
remains. Its index goes with it. A rollback adds the column back empty.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0295_remove_product_market'),
    ]

    operations = [
        migrations.RunSQL(
            'ALTER TABLE shop_product DROP COLUMN market',
            'ALTER TABLE shop_product ADD COLUMN market boolean NOT NULL DEFAULT false; '
            'CREATE INDEX shop_product_market_a12af27a ON shop_product (market)',
        ),
    ]
