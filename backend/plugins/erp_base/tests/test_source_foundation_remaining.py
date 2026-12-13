import json
from pathlib import Path
from datetime import datetime
from django.apps import apps
from django.test import SimpleTestCase, TestCase
from plugins.erp_base import source_foundation_scalars as scalar
from plugins.erp_base.source_foundation_periods import periods, parameter_first_date
from plugins.erp_base.source_quality_reports import rows


def model(name):
    return apps.get_model('erp_base','SourceDye'+name)


class ScalarRemainingTests(SimpleTestCase):
    def test_current_sql_results_and_errors(self):
        evidence=json.loads(Path(__file__).with_name('foundation_remaining_results.json').read_text(encoding='utf8'))
        functions={'L2U':scalar.uppercase_number,'fn_GetDyeVat':scalar.dye_vat,'fn_ExpandRange':scalar.expand_range}
        for probe in evidence['probes']:
            with self.subTest(probe=probe):
                if probe['ok']:
                    self.assertEqual(functions[probe['name']](*probe['args']),probe['value'])
                else:
                    with self.assertRaises((ValueError,OverflowError)):
                        functions[probe['name']](*probe['args'])

    def test_elapsed_boundaries_future_null_and_original_day_threshold(self):
        now=datetime(2026,10,16,9,0,0)
        self.assertEqual(scalar.elapsed(datetime(2026,10,16,8,59,59),now),'0时1分')
        self.assertEqual(scalar.elapsed(datetime(2026,10,15,9,0,0),now),'24时0分')
        self.assertEqual(scalar.elapsed(datetime(2026,10,15,8,59,59),now),'1天1时')
        self.assertEqual(scalar.elapsed(datetime(2026,10,16,9,1,0),now),'0时-1分')
        self.assertEqual(scalar.elapsed(None,now),'')

    def test_two_pinyin_algorithms_keep_trailing_space_loop_difference(self):
        self.assertEqual(scalar.pinyin('甲乙 '),'JY')
        self.assertEqual(scalar.pinyin('甲乙 ','second'),'J')
        self.assertEqual(scalar.pinyin(' A '),' A')
        self.assertEqual(scalar.pinyin(None),'')

    def test_station_split_keeps_empty_inner_segments_and_null_delimiter_tail(self):
        self.assertEqual(scalar.station_split(';01;;02;',';'),[{'StationID':v} for v in ['', '01','','02']])
        self.assertEqual(scalar.station_split('01;02',None),[{'StationID':'01;02'}])
        with self.assertRaises(ValueError):
            scalar.station_split('01','')


class AccountPeriodTests(TestCase):
    def test_account_period_exclusive_end_leap_and_parameter_variant(self):
        model('SAccMonth').objects.create(old_acc_month=2,old_start_time='01-28',old_end_time='02-28')
        self.assertEqual(periods(datetime(2024,2,20)),(datetime(2024,1,28),datetime(2024,2,29)))
        self.assertEqual(periods(datetime(2024,2,28)),(None,None))
        model('SSysParams').objects.create(old_param_name='BegJan',old_description='12-28')
        model('SSysParams').objects.create(old_param_name='EndJan',old_description='01-28')
        self.assertEqual(parameter_first_date(datetime(2024,12,29)),datetime(2024,12,28))

