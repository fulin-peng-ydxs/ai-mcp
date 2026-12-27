import io
from contextlib import redirect_stdout
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from presenters.yuque import present
from scripts.verify_yuque import collect, inventory


def document(doc_id):
    return {"id": doc_id, "slug": str(doc_id)}


def listing(ids, reported, source="book", **args):
    return present("list_docs", dict(docs=list(map(document, ids)), reported_total=reported,
                                     reported_source=source), args)


class DocumentCounts(unittest.TestCase):
    def test_shelf_lag_with_installed_extension(self):
        docs = list(map(document, range(1, 16)))
        old = dict(docs=docs, total=14, total_source="book", complete=False)
        actual = present("list_docs", old, dict(offset=10, limit=5))
        self.assertEqual(actual, listing(range(1, 16), 14, offset=10, limit=5))
        self.assertEqual(actual["total"], 15)
        self.assertEqual(actual["total_source"], "docs")
        self.assertEqual(actual["reported_total"], 14)
        self.assertFalse(actual["complete"])
        self.assertIsNone(actual["next_offset"])

    def test_missing_and_disagreeing_counts(self):
        for source, reported, ids, complete in (
                ("unknown", None, [], False), ("unknown", None, [1], False),
                ("book", 0, [], True), ("book", 0, [1], False),
                ("meta", 0, [], True), ("meta", 3, [1, 2], False),
                ("meta", 1, [1, 2], False), ("meta", 2, [1, 2], True)):
            with self.subTest(source=source, reported=reported, ids=ids):
                result = listing(ids, reported, source)
                self.assertEqual((result["total"], result["available"]), (len(ids), len(ids)))
                self.assertEqual(result["complete"], complete)
                self.assertEqual((result["reported_total"], result["reported_source"]), (reported, source))

    def test_malformed_report_does_not_become_a_count(self):
        for source, reported in (("unknown", 0), ("meta", True), ("book", -1), ("other", 1)):
            with self.subTest(source=source, reported=reported), self.assertRaises(ValueError):
                listing([1], reported, source)

    def test_deduplication_precedes_paging_and_preserves_first_record(self):
        data = dict(docs=[document(1), document(2), dict(id=1, slug="other"), document(3)],
                    reported_total=3, reported_source="meta")
        first = present("list_docs", data, dict(limit=2))
        last = present("list_docs", data, dict(limit=2, offset=first["next_offset"]))
        self.assertEqual(first["docs"] + last["docs"], list(map(document, (1, 2, 3))))
        for page in (first, last):
            self.assertEqual((page["total"], page["available"], page["duplicate_count"]), (3, 3, 1))
            self.assertFalse(page["complete"])
        self.assertIsNone(last["next_offset"])


class Inventory(unittest.TestCase):
    def call(self, tool, offset, limit, book_id=None):
        args = dict(offset=offset, limit=limit)
        if tool == "list_books":
            return present(tool, dict(books=[dict(id=1, items_count=0), dict(id=2, items_count=2)], groups=1), args)
        ids = range(1, 103) if book_id == 1 else (102, 103)
        if tool == "list_docs":
            return listing(ids, 0 if book_id == 1 else 2, **args)
        nodes = [dict(type="DOC", doc_id=i, slug=str(i)) for i in ids]
        if book_id == 2:
            nodes.pop()
        return present(tool, dict(nodes=[dict(type="TITLE"), *nodes]), args)

    def test_full_inventory_counts_across_pages_and_books_even_if_shelf_is_zero(self):
        with redirect_stdout(io.StringIO()):
            summary = inventory(self)
        self.assertEqual(summary, dict(books=2, documents=103, empty_lists=0, repeated_ids=1,
                                       unconfirmed=1, shelf_differences=1, toc_differences=1))

    def test_unstable_pagination(self):
        class Changing:
            def call(self, tool, offset, limit):
                return dict(docs=[document(offset+1)], offset=offset, available=2+offset,
                            next_offset=1 if offset == 0 else None)
        with self.assertRaisesRegex(ValueError, "changed"):
            collect(Changing(), "list_docs", "docs")
