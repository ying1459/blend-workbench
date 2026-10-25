"""Only initialize the explicitly isolated QA profile; never the user's configuration."""
from pathlib import Path
import os
import bpy
root=Path(__file__).resolve().parents[1]/'test-results'
config=Path(os.environ['BLENDER_USER_CONFIG']).resolve()
assert config.is_relative_to(root.resolve())
assert Path(bpy.utils.user_resource('CONFIG')).resolve()==config
bpy.context.preferences.view.show_splash=False
temp=config.parent/'tmp';temp.mkdir(exist_ok=True)
bpy.context.preferences.filepaths.temporary_directory=str(temp)+os.sep
bpy.ops.wm.save_userpref()
