"""Record bounded UI verification; do not imply another online modeling run."""
from pathlib import Path
import hashlib,json,shutil

root=Path(__file__).resolve().parents[1]
shared=Path('E:/Blender/Plugin')
target=shared/'addons'/'blend_workbench'
record_path=shared/'Blend Workbench 安装记录.json'
record=json.loads(record_path.read_text(encoding='utf-8'))
assert record['version']=='0.6.0'
for item in record['manifest']:
    installed=target/item['path'];source=root/'blend_workbench'/item['path']
    expected=item['sha256']
    assert hashlib.sha256(installed.read_bytes()).hexdigest()==expected
    assert hashlib.sha256(source.read_bytes()).hexdigest()==expected
reports=[]
for version in ('4.5','5.2'):
    folder=root/'test-results'/('workspace-installed-'+version)
    report=json.loads((folder/'result.json').read_text(encoding='utf-8'))
    assert report['passed'] and report['addon']==[0,6,0] and report['online_model_requests']==0
    assert Path(report['module']).resolve()==(target/'addon.py').resolve()
    reports.append(report)
    output=shared/'blend_workbench_examples'/'workspace-0.6'/version
    output.mkdir(parents=True,exist_ok=True)
    for name in ('result.json','floating-chat.png','native-input.png','reference-canvas.png'):
        shutil.copy2(folder/name,output/name)
record.update(verification='focused installed-code UI checks passed on Blender 4.5.5 and 5.2.2',
              ui_checks={r['blender']:len(r['checks']) for r in reports},online_model_requests_this_update=0,
              visual_style='neutral charcoal and mist blue; global Blender theme unchanged',
              verification_scope='Native UI interaction and image/request wiring only; not a new live modeling or OS drag/IME/clipboard test')
record_path.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
shutil.copy2(root/'README.md',shared/'Blend Workbench 0.6 使用说明.md')
shutil.copy2(root/'MIXAR_COMPARISON.md',shared/'Blend Workbench 0.6 Mixar 对照.md')
report={'version':'0.6.0','manifest_files_verified':len(record['manifest']),'reports':reports,
        'archive_sha256':record['archive_sha256'],'backup':record['backup'],
        'other_addons_modified':False,'global_preferences_modified':False}
(root/'test-results'/'release-0.6.0.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({k:v for k,v in record.items() if k not in {'manifest'}},ensure_ascii=True))
