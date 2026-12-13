"""生成现行录单与打印使用的入口和模板。"""
import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
TARGET=ROOT/'backend/plugins/erp_base'


def build(snapshot,printing):
    evidence=json.loads(snapshot.read_text(encoding='utf-8-sig'))
    inventory=json.loads((ROOT/'docs/erp-remaining-inventory-20261016.json').read_text(encoding='utf8'))
    financial={r['name'] for r in inventory['axes']['旧界面配置入口'] if r['status']=='财务暂缓'}
    fields=defaultdict(list)
    for row in evidence['ui_fields']:fields[row['DataTableName']].append(row)
    entries=[{'table':row,'fields':fields[row['DataTableName']], 'finance':row['DataTableName'] in financial} for row in evidence['ui_tables']]
    assert len({r['table']['DataTableName'] for r in entries})==len(entries)
    reports=[json.loads(line)['values'] for line in (printing/'dye.s_RptInfo.jsonl').open(encoding='utf8')]
    catalog={'entries':entries}
    for name,value in [('source_phase6_catalog',catalog),('source_phase6_templates',reports)]:
        payload=json.dumps(value,ensure_ascii=False,separators=(',',':')).encode('utf8')
        (TARGET/(name+'.json.gz')).write_bytes(gzip.compress(payload,mtime=0))
    print(f'业务入口 {len(entries)} 个，打印模板 {len(reports)} 个')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--snapshot',type=Path,required=True);parser.add_argument('--printing',type=Path,required=True)
    args=parser.parse_args();build(args.snapshot,args.printing)
