import json
import os
import tempfile
import unittest

from booksort.library import db as library_db
from booksort.library import digitization as ld
from booksort.library import slims_exporter as sx


class TestAccessionExport(unittest.TestCase):
    def test_interleaved_allocations_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = library_db.LibraryDB(os.path.join(tmp, "books.db"), base_dir=tmp)
            try:
                def save(title, uid, codes):
                    return ld.save_slims_book_to_db(
                        db,
                        {"title": title, "isbn": {"A": "9780306406157", "B": "9780140328721"}[title],
                         "slims_record": {}},
                        dkcb_alloc={"dkcb_first": codes[0], "dkcb_list": codes},
                        copy_count=len(codes), save_uid=uid,
                    )

                save("A", "a", ["GK00001"])
                save("B", "b", ["GK00002"])
                save("A", "a2", ["GK00003"])
                save("A", "a3", ["GK00004", "GK00005"])
                book = save("A", "a3", ["GK00004", "GK00005"])
                self.assertEqual(book["total_copies"], 4)
                self.assertEqual(json.loads(book["slims_json"])["Mã ĐKCB"], "GK00001")
                _, labels = sx.build_slims_from_db(db)
                expected = {"A": ["GK00001", "GK00003", "GK00004", "GK00005"], "B": ["GK00002"]}
                for title, codes in expected.items():
                    self.assertCountEqual(
                        [row["Số ĐKCB"] for row in labels if row["Tên Sách"] == title], codes
                    )
            finally:
                db.close()
