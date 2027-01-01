"""Read-time checks for the page picture stream."""
import unittest

import test_page_pictures as fixtures

P, S = fixtures.P, fixtures.S
ART = "art_" + "0" * 26
PAGE = "pg_" + "0" * 26
KEY = "bromigos/940-1/render.png"


class ReadRules(unittest.TestCase):
    def test_picture_record_must_be_local_supported_and_bounded(self):
        for key, size in ((KEY, P.MAX_PICTURE_BYTES + 1), (KEY, None),
                          ("https://example.com/render.png", 1),
                          ("another/940-1/render.png", 1),
                          ("bromigos/940-1/render.svg", 1)):
            with self.subTest(key=key, size=size):
                self.assertFalse(P.streamable_picture("bromigos", key, size))
        self.assertTrue(P.streamable_picture("bromigos", KEY, P.MAX_PICTURE_BYTES))


@unittest.skipUnless(fixtures.DSN, "SESSIONS_TEST_DSN is not set")
class Stream(fixtures.Live):
    def get_picture(self, page, artifact, sub=fixtures.MEMBER, method="GET"):
        return self.reader.handle(method, f"/v1/t/bromigos/pages/{page}/pictures/{artifact}",
                                  {"authorization": f"Bearer {fixtures.KEYS.token(sub=sub, scp=fixtures.READ)}"},
                                  "192.0.2.4", b"")

    def test_picture_get_requires_page_access_and_a_reference(self):
        status, saved = self.ghost_save(91, "stream-picture", fixtures.PICTURES[:1])
        self.assertEqual(status, 200, saved)
        page = saved["page_id"]
        artifact = self.ids[KEY]
        fixtures.FakeS3.seen.clear()
        served = self.get_picture(page, artifact)
        self.assertIsInstance(served, S.Download, served)
        try:
            self.assertEqual((served.status, served.headers["Content-Type"], b"".join(served.chunks)),
                             (200, "image/png", fixtures.RENDER_BYTES))
        finally:
            served.close()
        self.assertEqual(len(fixtures.FakeS3.seen), 1)
        for target, reference, sub in (
            (PAGE, artifact, fixtures.MEMBER),
            (page, ART, fixtures.MEMBER),
            (page, "https:%2F%2Fexample.com%2Frender.png", fixtures.MEMBER),
            (page, self.ids["bromigos/941-1/theirs.png"], fixtures.MEMBER),
            (page, self.ids["bromigos/940-1/huge.png"], fixtures.MEMBER),
            (page, artifact, fixtures.T.VIEWER),
        ):
            with self.subTest(target=target, reference=reference, sub=sub):
                self.assertIn(self.get_picture(target, reference, sub)[0], (400, 403, 404))
        self.assertGreaterEqual(self.get_picture(page, artifact, method="POST")[0], 400)
        status, edited = self.send("POST", "/v1/t/bromigos/pages", fixtures.TP.page_body(
            93, name="stream-picture", widgets=[{**fixtures.WIDGET, "options": {"items": fixtures.PICTURES[:1]}}],
            page=page, base=saved["version"], audience="owners"))
        self.assertEqual(status, 200, edited)
        self.assertEqual(self.get_picture(page, artifact)[0], 404)
        self.assertEqual(len(fixtures.FakeS3.seen), 1)

    def test_storage_object_cannot_exceed_picture_limit(self):
        status, saved = self.ghost_save(92, "stream-size", fixtures.PICTURES[:1])
        self.assertEqual(status, 200, saved)
        path = "/agent-media/" + KEY
        self.addCleanup(fixtures.FakeS3.objects.__setitem__, path, fixtures.RENDER_BYTES)
        fixtures.FakeS3.objects[path] = b"x" * (P.MAX_PICTURE_BYTES + 1)
        self.assertEqual(self.get_picture(saved["page_id"], self.ids[KEY])[0], 404)

    def test_picture_get_revalidates_records_referenced_by_stored_declaration(self):
        import psycopg

        unsupported = "bromigos/940-1/render.svg"
        status, answer = self.post([fixtures.artifact(9, self.own, 9401, unsupported, "render.svg", 128)])
        self.assertEqual(status, 200, answer)
        status, saved = self.ghost_save(94, "stream-record-validation", fixtures.PICTURES[:1])
        self.assertEqual(status, 200, saved)
        for key, artifact in ((unsupported, answer["receipts"][0]["artifact_id"]),
                              ("bromigos/940-1/huge.png", self.ids["bromigos/940-1/huge.png"])):
            with self.subTest(key=key):
                # Simulate a stored reference that predates save-time validation.
                # Use the real schema and reader without relaxing the writer.
                with psycopg.connect(fixtures.DSN, dbname=self.dbname) as conn:
                    conn.execute(
                        "UPDATE page_version SET declaration = jsonb_set(declaration, "
                        "'{widgets,0,options,items,0,picture}', to_jsonb(%s::text)) "
                        "WHERE tenant_id = %s AND page_id = %s AND number = %s",
                        (key, self.bromigos.id, saved["page_id"], saved["version"]),
                    )
                fixtures.FakeS3.seen.clear()
                self.assertEqual(self.get_picture(saved["page_id"], artifact)[0], 404)
                self.assertEqual(fixtures.FakeS3.seen, [])
