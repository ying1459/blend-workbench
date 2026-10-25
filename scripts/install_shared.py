"""Update only our shared addon; preserve a full recoverable copy before writes."""
from pathlib import Path
from datetime import datetime
import ast,hashlib,json,shutil,zipfile

root=Path(__file__).resolve().parents[1]
shared=Path('E:/Blender/Plugin').resolve()
target=(shared/'addons'/'blend_workbench').resolve()
assert target.is_relative_to(shared) and target.name=='blend_workbench'
info=next(ast.literal_eval(n.value) for n in ast.parse((root/'blend_workbench'/'__init__.py').read_text(encoding='utf-8')).body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='bl_info' for t in n.targets))
version='.'.join(map(str,info['version']))
archive=root/'release'/f'blend_workbench-{version}.zip'
backup=shared/'addon_backups'/('blend_workbench_upgrade_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
backup.mkdir(parents=True,exist_ok=False)
if target.exists():shutil.copytree(target,backup/'blend_workbench')
record=shared/'Blend Workbench 安装记录.json'
if record.exists():shutil.copy2(record,backup/record.name)
files=[]
with zipfile.ZipFile(archive) as package:
    assert package.testzip() is None
    for name in package.namelist():
        path=Path(name)
        assert path.parts[0]=='blend_workbench' and '..' not in path.parts
        dest=(target/Path(*path.parts[1:])).resolve()
        assert dest.is_relative_to(target)
        dest.parent.mkdir(parents=True,exist_ok=True)
        data=package.read(name)
        stage=dest.with_name(dest.name+'.bw-update')
        stage.write_bytes(data);stage.replace(dest)
        digest=hashlib.sha256(data).hexdigest()
        assert hashlib.sha256(dest.read_bytes()).hexdigest()==digest
        files.append({'path':str(dest.relative_to(target)),'sha256':digest})
shutil.copy2(archive,shared/archive.name)
short='.'.join(version.split('.')[:2])
shutil.copy2(root/'README.md',shared/f'Blend Workbench {short} 使用说明.md')
shutil.copy2(root/'MIXAR_COMPARISON.md',shared/f'Blend Workbench {short} Mixar 对照.md')
result={'installed_at':datetime.now().astimezone().isoformat(),'version':version,
        'shared_addon_directory':str(target),'archive':str(shared/archive.name),
        'archive_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'verified_files':len(files),
        'backup':str(backup),'preferences_modified':False,'other_addons_modified':False,
        'verification':'pending focused installed-code checks','entry':'3D View > N > AI 工作台 > 悬浮聊天 / 生成画布',
        'manifest':files}
record.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({k:v for k,v in result.items() if k!='manifest'},ensure_ascii=False))
