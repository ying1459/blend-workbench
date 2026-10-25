# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene-edit preflight and cooperative Python deadline, NOT an OS security sandbox."""
import ast
import builtins
import contextlib
import io
import sys
import time

from .core import WorkbenchError

MODULES = {'bpy', 'bmesh', 'mathutils', 'math', 'random', 'collections', 'itertools', 'functools', 'statistics', 'array', 'colorsys'}
DENIED = {'open', 'exec', 'eval', 'compile', 'globals', 'locals', 'vars', '__import__', 'input', 'breakpoint',
          'memoryview', 'type', 'object', 'super', 'help', 'exit', 'quit'}
ATTRS = {'handlers', 'timers', 'driver_namespace', 'preferences', 'addons', 'utils', 'as_pointer',
         'load', 'save', 'write', 'write_text', 'write_bytes', 'driver_add', 'user_remap',
         'wm', 'script', 'console', 'export_scene', 'export_mesh', 'render', 'library', 'libraries'}


def preflight(code):
    if not isinstance(code, str) or not code.strip() or len(code) > 64000:
        raise WorkbenchError('单个 Agent 动作需包含非空脚本，最多 64,000 字符。')
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(n.name.split('.')[0] not in MODULES for n in node.names):
                raise WorkbenchError('自动建模仅使用 Blender 和数学相关模块。')
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module or node.module.split('.')[0] not in MODULES:
                raise WorkbenchError('自动建模模块超出允许范围。')
        elif isinstance(node, ast.Name) and (node.id in DENIED or node.id.startswith('__') and node.id != '__name__'):
            raise WorkbenchError('自动建模不执行动态求值或系统访问：' + node.id)
        elif isinstance(node, ast.Attribute) and (node.attr.startswith('_') or node.attr in ATTRS):
            raise WorkbenchError('自动建模不修改文件、系统设置或持久化回调：' + node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and '__' in node.value:
            raise WorkbenchError('请使用普通建模属性，不使用反射访问。')
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {'getattr', 'setattr', 'hasattr', 'delattr'}:
            attr = node.args[1] if len(node.args) > 1 else None
            if not isinstance(attr, ast.Constant) or not isinstance(attr.value, str) or attr.value.startswith('_') or attr.value in ATTRS:
                raise WorkbenchError('属性检查请使用明确的普通属性名称。')
        elif isinstance(node, (ast.While, ast.ClassDef, ast.AsyncFunctionDef, ast.Await)):
            raise WorkbenchError('请把建模操作拆成短小、有限的同步步骤。')
    return compile(tree, '<Blend Workbench Agent>', 'exec')


class Interrupted(BaseException):
    pass


class Output(io.TextIOBase):
    def __init__(self):
        self.value = ''
    def write(self, text):
        self.value = (self.value + str(text))[-16000:]
        return len(text)
    def flush(self):
        pass


def execute(compiled, cancel, output, deadline=20):
    import bpy
    allowed = {k: getattr(builtins, k) for k in (
        'abs', 'all', 'any', 'bool', 'dict', 'enumerate', 'filter', 'float', 'format', 'frozenset', 'int',
        'isinstance', 'issubclass', 'iter', 'len', 'list', 'map', 'max', 'min', 'next', 'pow', 'print',
        'range', 'reversed', 'round', 'set', 'slice', 'sorted', 'str', 'sum', 'tuple', 'zip',
        'getattr', 'setattr', 'hasattr', 'Exception', 'ValueError', 'TypeError', 'RuntimeError',
        'KeyError', 'IndexError', 'AttributeError', 'ZeroDivisionError', 'StopIteration')}
    def importing(name, globals=None, locals=None, fromlist=(), level=0):
        if level or name.split('.')[0] not in MODULES:
            raise WorkbenchError('模块超出建模范围。')
        return builtins.__import__(name, globals, locals, fromlist, level)
    allowed['__import__'] = importing
    end = time.monotonic() + deadline
    previous = sys.gettrace()
    def trace(frame, event, arg):
        if cancel.is_set():
            raise Interrupted('用户已停止；可能已有部分场景修改。')
        if time.monotonic() > end:
            raise Interrupted('单步 Python 运行超过 20 秒，已停止后续操作；请缩小步骤。')
        return trace
    try:
        sys.settrace(trace)
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            exec(compiled, {'__builtins__': allowed, '__name__': '__blend_workbench_agent__', 'bpy': bpy})
    finally:
        sys.settrace(previous)
