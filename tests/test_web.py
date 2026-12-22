import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import copy
import os
import re
import shutil
import subprocess
import unittest

import reviews
from test_diff_review import build, make_repo

NODE = shutil.which('node')
# Closes an attribute and a textarea before it opens elements of its own.
HOSTILE = '"></textarea><img src=x onerror=alert(1)><script>alert(2)</script>'
NODE_WANTED = (18, 20)  # node:test and `node --test --test-reporter`


def hostile(data: dict) -> dict:
    """The same review data with HTML in every string a reader or a tool writes."""
    d = copy.deepcopy(data)
    for key in ('title', 'subtitle', 'ref_label', 'base', 'merge_base', 'generated', 'repo_root'):
        d[key] = f'{key} {HOSTILE}'
    d['notes'] = [HOSTILE]
    for f in d['findings']:
        f.update(title=HOSTILE, body=HOSTILE, meta={HOSTILE: HOSTILE})
        for loc in f['locations']:
            loc['raw'] = HOSTILE
    for file in d['files'].values():
        file['lines'] = [HOSTILE for _ in file['lines']]
        if file.get('removed_text'):
            file['removed_text'] = {k: [HOSTILE] for k in file['removed_text']}
    return d


def write_pages(folder) -> None:
    """viewer.html and diff.html as the server builds them, and a variant of each with hostile text."""
    folder.mkdir(parents=True, exist_ok=True)
    _out, diff = build(make_repo('web-diff'), session_id=None)
    diff['page'] = 'web-diff'  # else named after the day and time
    for name, data in (('viewer', support.sample_page('web-viewer')), ('diff', diff)):
        for file, content in ((name, data), (f'{name}-hostile', hostile(data))):
            (folder / f'{file}.html').write_text(reviews.fill_template(content), encoding='utf-8')


class WebPagesTest(unittest.TestCase):
    """The JavaScript of the built pages, run in Node: tests/js/*.test.js."""

    def test_javascript(self):
        if not NODE:
            self.skipTest('node is not on PATH: the JavaScript tests in tests/js need it')
        asked = subprocess.run([NODE, '--version'], capture_output=True, text=True, timeout=30)
        version = re.match(r'v(\d+)\.(\d+)', asked.stdout)
        if asked.returncode or not version:
            self.fail(f'`{NODE} --version` failed with exit {asked.returncode}: {asked.stderr or asked.stdout!r}')
        if (int(version[1]), int(version[2])) < NODE_WANTED:
            self.skipTest(f'node {asked.stdout.strip()} is older than {NODE_WANTED[0]}.{NODE_WANTED[1]}')
        pages = support.SCRATCH / 'web-pages'
        write_pages(pages)
        tests = sorted((support.TESTS / 'js').glob('*.test.js'))
        self.assertTrue(tests, 'no *.test.js under tests/js')
        env = {**os.environ, 'ABHR_PAGES': str(pages)}
        # One run per file, all at once, so that each file has to report tests of its own.
        runs = [(test.name, subprocess.Popen([NODE, '--test', '--test-reporter=tap', str(test)], env=env, text=True,
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)) for test in tests]
        for name, run in runs:
            with self.subTest(file=name):
                try:
                    out, _ = run.communicate(timeout=120)
                finally:
                    run.kill()
                self.assertEqual(run.returncode, 0, '\n' + out)
                self.assertRegex(out, r'(?m)^# pass [1-9]', f'{name} ran no test')


if __name__ == '__main__':
    unittest.main()
