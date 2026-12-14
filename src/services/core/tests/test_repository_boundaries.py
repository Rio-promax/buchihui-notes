import ast
import os
import re
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[1]
ROOT = CORE.parents[3]


def test_inner_layer_imports():
    for layer in ('domain', 'ports'):
        allowed = {'app.domain', f'app.{layer}'}
        for path in (CORE / 'app' / layer).rglob('*.py'):
            package = '.'.join(path.parent.relative_to(CORE).parts)
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    module = resolve_name('.' * node.level + (node.module or ''), package)
                    names = [f'{module}.{alias.name}' for alias in node.names]
                else:
                    continue
                for name in names:
                    assert (name.split('.')[0] in sys.stdlib_module_names or
                            '.'.join(name.split('.')[:2]) in allowed), (path, node.lineno, name)


def test_tracked_product_directories():
    files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT)
    tracked = set(files.decode().split(chr(0)))
    for file in tracked:
        assert not file.startswith('.research/'), file
        if file.startswith('.agents/skills/') and file.endswith('/SKILL.md'):
            assert file.removeprefix('.agents/') not in tracked, file
        if not file.startswith('product/'):
            continue
        parts = file.split('/')
        if len(parts) < 3:
            continue
        assert parts[1] in {'docs', 'src', 'local', 'installer', 'tools'}, file
        if parts[1] == 'docs':
            assert parts[2] in {'README.md', '基线', '过程', '历史参考', '临时', 'assets', '.backup-09-19'}, file
        if file.startswith('product/src/services/core/app/'):
            assert not {'base_foundation', 'model_wrappers', 'business_modules'} & set(parts[5:-1]), file


def test_agent_entry_links():
    for entry in [ROOT / 'AGENTS.md', *(ROOT / 'skills').glob('*/SKILL.md')]:
        links = re.findall(r'\]\(([^ )#]+\.md)(?:#[^)]*)?\)', entry.read_text(encoding='utf-8'))
        for link in links:
            if '://' not in link:
                assert (entry.parent / link).is_file(), (entry, link)


def test_pull_request_progress_records():
    base = os.environ.get('PROGRESS_BASE')
    if not base:
        pytest.skip('Requires a pull request base revision')
    diff = subprocess.check_output(
        ['git', 'diff', '--name-status', '--no-renames', '-z', f'{base}...HEAD', '--', 'product'],
        cwd=ROOT,
    ).decode().split(chr(0))
    changes = dict(zip(diff[1::2], diff[:-1:2], strict=True))
    if not any(path.startswith('product/src/') for path in changes):
        return
    updated = {path for path, status in changes.items() if status in {'A', 'M'}}
    assert 'product/docs/基线/当前进度台账.md' in updated, '缺少当前进度台账更新'
    assert any(
        re.fullmatch(r'product/docs/过程/(?:\d{4}-(?:0[1-9]|1[0-2])|审计)/.+\.md', path)
        for path in updated
    ), '缺少按月归档的任务记录或审计记录'
