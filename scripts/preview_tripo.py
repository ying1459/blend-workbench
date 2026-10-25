"""Read-only startup. Any paid operations remain user actions in the workbench."""
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from blend_workbench.tripo import TripoConnection
from blend_workbench.host import WorkbenchHost
c=TripoConnection()
def imported(path, rid):
    h.finish_import(rid, 'blocked', '这是只读浏览器预览；请从 Blender 插件打开以导入场景。')
h=WorkbenchHost(c,imported,target_label='只读预览（未连接 Blender）')
print(h.url,flush=True)
try:
    while True:time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    h.close()
    c.close()
