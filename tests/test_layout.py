import support  # noqa: F401  first: points the tool at a scratch environment before it is imported

import json
import os
import shutil
import unittest
from pathlib import Path

import render
import rereview
import reviews
import store

OUT = support.OUT
J = '20261020-120001-stage-page-01'


def forget(*pages: str) -> None:
    """Remove the folders a test left in out/ for these pages."""
    for page in pages:
        shutil.rmtree(OUT / page, True)


def snapshot(*pages: str) -> dict:
    """What out/ holds for these pages, and latest.html: {path under out/: bytes, 'dir', or 'link->target'}."""
    shot = {}
    for name in sorted(os.listdir(OUT)):
        if name != 'latest.html' and name not in pages:
            continue
        top = OUT / name
        if top.is_symlink():
            shot[name] = 'link->' + os.readlink(top)
        elif top.is_dir():
            for root, dirs, files in os.walk(top):
                for d in dirs:
                    shot[os.path.relpath(os.path.join(root, d), OUT)] = 'dir'
                for f in files:
                    path = os.path.join(root, f)
                    shot[os.path.relpath(path, OUT)] = Path(path).read_bytes()
        else:
            shot[name] = top.read_bytes()
    return shot


def keep_latest(test: unittest.TestCase) -> None:
    """Put out/latest.html back as it was when the test ends (a link, a file, or nothing)."""
    latest = OUT / 'latest.html'
    if latest.is_symlink():
        saved = ('link', os.readlink(latest))
    elif latest.exists():
        saved = ('file', latest.read_bytes())
    else:
        saved = None

    def restore() -> None:
        latest.unlink(missing_ok=True)
        if saved and saved[0] == 'link':
            latest.symlink_to(saved[1])
        elif saved:
            latest.write_bytes(saved[1])

    test.addCleanup(restore)


class DeleteReviewTest(unittest.TestCase):
    def setUp(self):
        self.older = '20261020-100001-del-page-01'
        self.newer = '20261020-100002-del-page-02'
        self.addCleanup(forget, self.older, self.newer)
        keep_latest(self)
        support.write_page(self.older)
        support.write_page(self.newer)
        latest = OUT / 'latest.html'
        latest.unlink(missing_ok=True)
        latest.symlink_to(OUT / self.newer / 'page.html')

    def test_delete_removes_the_folder_and_repoints_latest(self):
        self.assertTrue(reviews.delete_review(self.newer))
        self.assertFalse((OUT / self.newer).exists())
        # Other tests may have pages newer than this one, so the newest is whatever is greatest now.
        newest = max(store.pages(), default=None)
        self.assertIsNotNone(newest)
        self.assertEqual(os.readlink(OUT / 'latest.html'), str(OUT / newest / 'page.html'))
        self.assertFalse(reviews.delete_review(self.newer))


class RereviewCommitTest(unittest.TestCase):
    def setUp(self):
        self.page = '20261020-110001-commit-page-01'
        self.folder = OUT / self.page
        self.addCleanup(forget, self.page)
        support.write_page(self.page)

    def test_commit_puts_staged_files_in_place_and_removes_the_staging_folder(self):
        folder = self.folder
        staging = folder / '.staging-cd34'
        staging.mkdir()
        (staging / 'decisions.json').write_text(json.dumps({'findings': {'W1': {'status': 'post'}}}), encoding='utf-8')
        (staging / 'review.json').write_text(json.dumps(support.sample_page(self.page, ref='new'), ensure_ascii=False),
                                             encoding='utf-8')
        (folder / 'freshness.json').write_text('{"ref": "old"}', encoding='utf-8')
        st = {'status': 'reviewing', 'to': 'new',
              'committing': [{'put': '.staging-cd34/decisions.json', 'to': 'decisions.json'},
                             {'drop': 'freshness.json'},
                             {'put': '.staging-cd34/review.json', 'to': 'review.json'}],
              'result': {'to': 'new', 'counts': {}, 'message': 'Reviewed new.'}}

        rereview._commit(self.page, st)

        self.assertEqual(json.loads((folder / 'decisions.json').read_text(encoding='utf-8')),
                         {'findings': {'W1': {'status': 'post'}}})
        self.assertEqual(store.page_data(self.page)['ref'], 'new')
        self.assertFalse((folder / 'freshness.json').exists())
        self.assertFalse(staging.exists())
        self.assertEqual(st['status'], 'done')

        # A job that died before it committed: its staging folder goes.
        stage = folder / '.staging-ee56'
        stage.mkdir()
        (stage / 'x.json').write_text('{}', encoding='utf-8')
        rereview._drop_staged(self.page, 'ee56')
        self.assertFalse(stage.exists())

    def test_stage_with_the_real_write_page_then_commit(self):
        self.addCleanup(forget, J)
        support.write_page(J)
        old = support.sample_page(J)
        new = support.sample_page(J, ref='new')
        st = {'status': 'reviewing', 'from': 'old', 'to': 'new',
              'result': {'to': 'new', 'counts': {}, 'message': 'Reviewed new.'}}

        steps = rereview._stage(J, 'ab99', st, old, new, {}, render.write_page)

        folder = OUT / J
        stage = folder / '.staging-ab99'
        self.assertEqual(sorted(os.listdir(stage)), ['decisions.json', 'page.html', 'review.json'])
        self.assertEqual(steps[-2:], [{'put': '.staging-ab99/page.html', 'to': 'page.html'},
                                      {'put': '.staging-ab99/review.json', 'to': 'review.json'}])
        # A worker that died halfway: the steps before the page's are in place, the page's two are still staged.
        for step in steps[:-2]:
            if step.get('put'):
                os.replace(folder / step['put'], folder / step['to'])
            elif step.get('drop'):
                (folder / step['drop']).unlink(missing_ok=True)

        rereview._commit(J, {**st, 'committing': steps}, late=True)

        self.assertEqual(store.page_data(J)['ref'], 'new')
        self.assertIn('"ref": "new"', (folder / 'page.html').read_text(encoding='utf-8'))
        self.assertFalse(stage.exists())
        before = snapshot(J)
        rereview._commit(J, {**st, 'committing': steps}, late=True)
        self.assertEqual(snapshot(J), before)


if __name__ == '__main__':
    unittest.main()
