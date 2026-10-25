"""Deterministic add-on ZIP and source ZIP; excludes sessions, credentials and references checkout."""
from pathlib import Path
import ast
import hashlib
import json
import zipfile

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'release';OUT.mkdir(exist_ok=True)
PACKAGE=ROOT/'blend_workbench'
tree=ast.parse((PACKAGE/'__init__.py').read_text(encoding='utf-8'))
info=next(ast.literal_eval(node.value) for node in tree.body if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='bl_info' for t in node.targets))
VERSION='.'.join(map(str,info['version']))
def include(path):
    return path.is_file() and '__pycache__' not in path.parts and path.suffix not in {'.pyc','.blend','.blend1','.log'}
def archive(target,files):
    with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED) as z:
        for path in sorted(files):
            info=zipfile.ZipInfo(path.relative_to(ROOT).as_posix(),date_time=(2026,10,24,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=0o644<<16
            z.writestr(info,path.read_bytes())
    return {'file':target.name,'bytes':target.stat().st_size,'sha256':hashlib.sha256(target.read_bytes()).hexdigest()}

addon=[p for p in PACKAGE.rglob('*') if include(p)]
results=[archive(OUT/f'blend_workbench-{VERSION}.zip',addon)]
project_metadata=[ROOT/name for name in ('LICENSE','.gitignore','.gitattributes') if (ROOT/name).is_file()]
source=addon+list(ROOT.glob('*.md'))+project_metadata+[p for folder in ('scripts','tests') for p in (ROOT/folder).rglob('*') if include(p)]
results.append(archive(OUT/f'blend_workbench-{VERSION}-source.zip',source))
(OUT/f'SHA256SUMS-{VERSION}.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
(OUT/'SHA256SUMS.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
for row in results:print(json.dumps(row))
