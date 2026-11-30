"""Explicit, optional server extensions; disabled in a default installation."""
from contextlib import nullcontext
from importlib import import_module
from pathlib import Path
import re
import sys


class Extension:
    assets = {}
    client = None
    stylesheet = None

    def prepare_config(self, config):
        return config

    def server_class(self, base):
        return base

    def configure(self, server, recording_root):
        pass

    def request_context(self, handler):
        return nullcontext()

    def handle_get(self, handler):
        return False

    def handle_post(self, handler):
        return False

    def before_action(self, handler, action, value):
        return False

    def recording_recorder(self, handler, body):
        return handler.server.recorder

    def decorate_state(self, handler, state):
        pass


def load_extension(config, directory, core):
    options = config.get('extension')
    if options is None:
        return Extension()
    if not isinstance(options, dict) or not isinstance(options.get('module'), str):
        raise ValueError('extension 必须指定本地 Python module')
    module = options['module']
    if not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', module):
        raise ValueError('extension.module 不是有效的 Python 模块名')
    if 'path' in options:
        path = options['path']
        if not isinstance(path, str) or not path:
            raise ValueError('extension.path 必须是本地目录')
        path = (Path(directory) / path).resolve()
        if not path.is_dir():
            raise ValueError('extension.path 目录不存在')
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    try:
        extension = import_module(module).create_extension(config, Path(directory), core)
    except (ImportError, AttributeError, TypeError) as error:
        raise ValueError(f'无法加载扩展 {module}：{error}') from error
    if not isinstance(extension, Extension):
        raise ValueError('扩展必须返回 Extension 实例')
    for name, asset in extension.assets.items():
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or not Path(asset).is_file():
            raise ValueError('扩展静态资源无效')
    if any(name and name not in extension.assets for name in (extension.client, extension.stylesheet)):
        raise ValueError('扩展前端入口未注册')
    return extension
