# The policy editor's plumbing: snapshots gain the "policy" product
# (the estate publisher's policy-state posts, contract section 10 --
# the ingest accepts the product once it is a model choice), and
# PolicyIntent gains its family ("pricing" by default, so every
# intent recorded before the buylist family existed is unchanged;
# "buylist" routes to the ladder's own version line, contract
# section 9).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('cost_management', '0040_policyintent'),
    ]

    operations = [
        migrations.AddField(
            model_name='policyintent',
            name='family',
            field=models.CharField(choices=[('pricing', 'Pricing'), ('buylist', 'Buylist')], default='pricing', max_length=16),
        ),
        migrations.AlterField(
            model_name='productoutcomesnapshot',
            name='product',
            field=models.CharField(choices=[('pulse', 'Pulse'), ('shelf', 'Shelf'), ('backoffice', 'Backoffice'), ('policy', 'Policy state')], max_length=16),
        ),
    ]
