from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('erp_production', '0025_delete_dyebatch_delete_dyebatchallocation_and_more'),
    ]

    operations = [
        migrations.AddIndex('sourcedyewprocess', models.Index(
            fields=('old_station_id', 'old_start_time'), name='erp_dye_work_station_start',
        )),
        migrations.AddIndex('sourcedyewprocess', models.Index(
            fields=('old_station_id', 'old_end_time'), name='erp_dye_work_station_end',
        )),
        migrations.AddIndex('sourcedyewprocess', models.Index(
            fields=('old_machine_id', 'old_start_time'), name='erp_dye_work_machine_start',
        )),
        migrations.AddIndex('sourcedyeprocessschedule', models.Index(
            fields=('old_plan_date', 'old_machine_id'), name='erp_dye_plan_date_machine',
        )),
    ]
