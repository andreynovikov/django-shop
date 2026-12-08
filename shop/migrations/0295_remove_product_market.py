"""
Product.market, the flag of the old Yandex.Market feed, is no longer read anywhere. The field leaves the model here,
while its column stays until a later deploy: the workers of the previous code still select it during the chain reload.
The column gets a database default meanwhile, so that the products the new code adds, without it, can be saved.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0294_product_image_sizes'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    'ALTER TABLE shop_product ALTER COLUMN market SET DEFAULT false',
                    'ALTER TABLE shop_product ALTER COLUMN market DROP DEFAULT',
                ),
            ],
            state_operations=[
                migrations.RemoveField(model_name='product', name='market'),
            ],
        ),
    ]
