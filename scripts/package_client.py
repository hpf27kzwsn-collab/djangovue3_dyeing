"""生成仅含客户运行代码与已构建前端的交付目录，不带旧库提取/开发资料。"""
import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_PACKAGES = ('application', 'core', 'plugins', 'system')
DEVELOPMENT_FILES = {
    'example_settings.py', 'generate_crud.py', 'load_init_data.py',
    'source_field_numbers.py', 'source_foundation_periods.py', 'source_foundation_views.py',
    'source_phase2_sampling.py', 'source_phase6_catalog_manifest.json',
}
DEFERRED_PRINT_FILES = {
    'source_phase6_calculated_print.py', 'source_phase6_date_format.py',
    'source_phase6_layout_manifest.json', 'source_phase6_layouts.py',
    'source_phase6_linear_print.py', 'source_phase6_page_info.py',
    'source_phase6_print_groups.py', 'source_phase6_print_rules.py', 'source_phase6_print_sources.py',
    'source_phase6_printing.py', 'source_phase6_projection_context.py',
    'source_phase6_projection_formulas.py', 'source_phase6_projection_overrides.py',
    'source_phase6_qr_print.py', 'source_phase6_rendering.py', 'source_phase6_templates.json.gz',
    'source_phase6_text_scripts.py',
}
DEFERRED_PRINT_REQUIREMENTS = ('qrcode==', 'python-barcode==')
IGNORE_BACKEND = shutil.ignore_patterns(
    '.*', '__pycache__', '*.pyc', 'tests', 'test*.py', 'fixtures', 'staticfiles', 'media',
    '*.sqlite3', '*.log', *DEVELOPMENT_FILES, *DEFERRED_PRINT_FILES,
)


def package(destination, web_dist):
    index = web_dist / 'index.html'
    if not index.is_file() or not (web_dist / 'static' / 'assets').is_dir():
        raise FileNotFoundError('请先构建对应版本的前端，再指定构建目录。')

    destination.mkdir(parents=True, exist_ok=False)
    backend = ROOT / 'backend'
    target = destination / 'backend'
    for package_name in BACKEND_PACKAGES:
        shutil.copytree(backend / package_name, target / package_name, ignore=IGNORE_BACKEND)
    trim_navigation_assets(target / 'plugins' / 'erp_base')
    shutil.copy2(backend / 'manage.py', target / 'manage.py')
    requirements = (backend / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    (target / 'requirements.txt').write_text(''.join(
        line + '\n' for line in requirements if not line.startswith(DEFERRED_PRINT_REQUIREMENTS)), encoding='utf-8')
    (target / 'compat' / 'wheels').mkdir(parents=True)
    wheel = 'kombu-5.6.2+dvadmin.1-py3-none-any.whl'
    shutil.copy2(backend / 'compat' / 'wheels' / wheel, target / 'compat' / 'wheels' / wheel)
    built = destination / 'web' / 'dist'
    shutil.copytree(web_dist / 'static', built / 'static', ignore=shutil.ignore_patterns('.*', '*.map'))
    shutil.copy2(index, built / 'index.html')
    shutil.copy2(ROOT / 'docs/客户ERP安装与使用.md', destination / '使用说明.md')
    (destination / 'database.ini.example').write_text(
        '[database]\nengine = postgresql\n\n[postgresql]\n'
        'name = customer_erp\nuser = customer_erp\npassword = 请填写客户数据库密码\n'
        'host = 127.0.0.1\nport = 5432\nsslmode = prefer\n', encoding='utf-8')
    print(destination)


def trim_navigation_assets(erp_base):
    path = erp_base / 'foundation_catalog.json'
    foundation = json.loads(path.read_text(encoding='utf-8'))
    definitions = {key: item for key, item in foundation['definitions'].items()
                   if item['path'][0] != '系统管理' or item['path'][1] == '设备接入设置'}
    titles = {key: value for key, value in foundation['model_titles'].items()
              if not value.startswith('旧平台来源：')}
    path.write_text(json.dumps({'model_titles': titles, 'definitions': definitions}, ensure_ascii=False),
                    encoding='utf-8')

    path = erp_base / 'business_navigation.json'
    navigation = json.loads(path.read_text(encoding='utf-8'))
    fields = ('entity', 'title', 'table', 'module')
    resources = {key: {name: item[name] for name in fields} for key, item in navigation['resources'].items()}
    path.write_text(json.dumps({'resources': resources}, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--web-dist', type=Path, required=True)
    args = parser.parse_args()
    package(args.destination.resolve(), args.web_dist.resolve())
