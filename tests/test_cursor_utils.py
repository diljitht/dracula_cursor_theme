import contextlib
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src'))

import cursor_utils  # noqa: E402
from cursor_utils import CursorBuilder, CursorMeta, CursorRender, Utils, XManifest  # noqa: E402

DRACULA = {
    '#282A36', '#44475A', '#6272A4', '#F8F8F2', '#8BE9FD', '#50FA7B',
    '#FFB86C', '#FF79C6', '#BD93F9', '#FF5555', '#F1FA8C',
}  # fmt: skip


def fake_symlink_to(link, target, target_is_directory=False):
    """Stand-in for symlinks, which need extra rights on Windows."""
    if link.exists():
        raise FileExistsError(link)
    source = link.parent / target
    link.write_bytes(source.read_bytes() if source.is_file() else str(target).encode())


@contextlib.contextmanager
def temp_cwd():
    previous = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            yield Path(tmp)
        finally:
            os.chdir(previous)


def run_cli(*args):
    return subprocess.run(
        [sys.executable, '-B', str(ROOT / 'src' / 'cursor_utils.py'), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class CursorUtilsTests(unittest.TestCase):
    def test_animation_frames_ignore_filesystem_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            for number in (1, 2, 3):
                Path(tmp, f'wait-{number:02}.svg').write_text('<svg/>')
            real_iterdir = Path.iterdir
            backwards = lambda self: iter(sorted(real_iterdir(self), reverse=True))  # noqa: E731
            cursor = CursorMeta('wait')
            with mock.patch.object(Path, 'iterdir', backwards):
                cursor.scan_size_and_render(tmp, [], delay=40)
        self.assertEqual(
            [src.name for src, _, _ in cursor.renders],
            ['wait-01.svg', 'wait-02.svg', 'wait-03.svg'],
        )

    def test_every_configured_alias_is_created_by_default(self):
        builder = CursorBuilder()
        link = builder.parse_args(['--x11']).x11_symlink
        cursors = builder.config['cursors'].values()
        names = {c['x11_name'] for c in cursors if 'x11_name' in c}
        aliases = [a for c in cursors for a in c.get('x11_symlinks', [])]
        with tempfile.TemporaryDirectory() as tmp:
            for name in names:
                Path(tmp, name).write_text(name)
            with mock.patch.object(Path, 'symlink_to', fake_symlink_to):
                for params in cursors:
                    CursorMeta(
                        params.get('x11_name', ''),
                        overrides=params.get('x11_symlinks', []),
                    ).post_x11_symlink(tmp, link)
            self.assertEqual([a for a in aliases if not Path(tmp, a).exists()], [])

    def test_each_render_uses_its_own_temporary_file(self):
        used = []

        def record(src, dst, width=0, height=0):
            used.append(src)
            self.assertTrue(src.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, 'a.svg')
            source.write_text('<svg/>')
            cursor = CursorMeta('a', renders=[(source, 'a_1.png', 1), (source, 'a_2.png', 2)])
            with mock.patch.object(Utils, 'svg_convert', record):
                cursor.render(CursorRender('t', '', tmp, []), tmp)
        self.assertNotEqual(used[0], used[1])
        self.assertFalse(any(path.exists() for path in used))

    def test_failing_tool_raises(self):
        with self.assertRaises(subprocess.CalledProcessError):
            Utils.run([sys.executable, '-c', 'raise SystemExit(3)'], wait=True)

    def test_rejected_builds_exit_with_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertNotEqual(run_cli('--hypr', '--out-dir', tmp).returncode, 0)
            self.assertNotEqual(run_cli('--out-dir', f'{tmp}/new').returncode, 0)

    def test_missing_x11_tools_fail_before_writing_output(self):
        with temp_cwd() as tmp, mock.patch('shutil.which', return_value=None):
            code = CursorBuilder().run(['--x11', '--out-dir', 'out', '--log-level', 'error'])
            self.assertEqual(code, 1)
            self.assertFalse((tmp / 'out').exists())

    def test_hyprcursor_builds_from_outside_the_repo(self):
        with temp_cwd() as tmp, mock.patch.object(Path, 'symlink_to', fake_symlink_to):
            code = CursorBuilder().run(['--hypr', '--out-dir', 'out', '--log-level', 'error'])
            self.assertEqual(code, 0)
            theme = tmp / 'out' / 'dracula-cursor-theme'
            self.assertTrue((theme / 'manifest.hl').is_file())
            with zipfile.ZipFile(theme / 'hyprcursors' / 'left_ptr.hlc') as archive:
                self.assertIn('#282A36', archive.read('left_ptr.svg').decode())

    def test_every_source_colour_maps_to_the_dracula_palette(self):
        colors = CursorBuilder().theme[cursor_utils.THEME_NAME]['colors']
        stray = set()
        with tempfile.TemporaryDirectory() as tmp:
            for source in (ROOT / 'svg' / 'groups').rglob('*.svg'):
                out = Path(tmp, source.name)
                Utils.svg_recolor(colors, source, out)
                for value in re.findall(r'(?:fill|stroke)="([^"]+)"', out.read_text()):
                    if value != 'none' and not value.startswith('url(') and value not in DRACULA:
                        stray.add(value)
        self.assertEqual(stray, set())

    def test_x_and_wayland_cursors_are_purple_with_a_dark_outline(self):
        colors = CursorBuilder().theme[cursor_utils.THEME_NAME]['colors']
        with tempfile.TemporaryDirectory() as tmp:
            paints = {}
            for name in ('X_cursor', 'wayland-cursor'):
                out = Path(tmp, f'{name}.svg')
                Utils.svg_recolor(colors, ROOT / 'svg/groups/shared' / f'{name}.svg', out)
                paints[name] = re.findall(r'(fill|stroke)="(#[0-9A-F]{6})"', out.read_text())
        self.assertEqual(paints['X_cursor'], [('fill', '#BD93F9'), ('stroke', '#282A36')])
        self.assertEqual(
            paints['wayland-cursor'],
            [('fill', '#BD93F9'), ('stroke', '#282A36'), ('fill', '#F8F8F2')],
        )

    def test_xcursor_theme_falls_back_to_adwaita(self):
        self.assertIn('Inherits=Adwaita', XManifest('n', 'd').dumps())

    def test_project_name_is_valid_for_packaging(self):
        with (ROOT / 'pyproject.toml').open('rb') as f:
            name = tomllib.load(f)['project']['name']
        self.assertRegex(name, r'^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$')


if __name__ == '__main__':
    unittest.main()
