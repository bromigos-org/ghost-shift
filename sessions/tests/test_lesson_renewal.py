"""Exercise lesson renewal through the real store, with PostgreSQL as in CI."""

from datetime import datetime, timezone

import test_learning
from test_requests import tenant_of


ADDED = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
KIND = "request.direction"


class LessonRenewalTest(test_learning.LearningCase):
    def add_lessons(self, kind):
        tenant = tenant_of(self.config)
        store = self.store
        ids = test_learning.ids
        lesson_id, legacy_id = ids.random_id("lsn"), ids.random_id("lsn")
        learning = test_learning.S.learning
        with self.pool.connection() as conn, conn.transaction():
            test_learning.S.as_tenant(conn, tenant.id)
            learning.add_lesson(conn, tenant.id, lesson_id, kind, None, "Use the house track.", ADDED)
            # The insert used before renewal tracking was introduced.
            conn.execute("INSERT INTO lesson (tenant_id, id, card_kind, words, created_at) VALUES (%s, %s, %s, %s, %s)",
                         (tenant.id, legacy_id, kind, "Keep the title short.", ADDED))
        return tenant, store, lesson_id, legacy_id

    def test_prediction_fires_new_lesson_once_and_metadata_survives_reload(self):
        tenant, store, lesson_id, _legacy_id = self.add_lessons(KIND)
        with self.pool.connection() as conn, conn.transaction():
            test_learning.S.as_tenant(conn, tenant.id)
            lessons = test_learning.S.learning.lessons_for(conn, tenant.id, KIND)
        self.assertEqual(next(lesson for lesson in lessons if lesson["words"] == "Use the house track.")["fire_count"], 0)
        for number in (7421, 7422):
            request = self.open_request(f"renewal-{number}", anchor=f"github:42#{number}")
            key = f"request:{request['request_id']}"
            card = next(card for card in self.cards() if card["card_key"] == key)
            self.assertEqual(card.get("lesson_ids"), [lesson_id])
            self.assertEqual(len(card["lessons"]), 2)
            payload = {"card_key": key, "choice": "house", "why": "The owner prefers the house track.", "lesson_ids": card["lesson_ids"]}
            self.assertEqual(self.lead("POST", "/v1/learn/predictions", {**payload, "lesson_ids": [lesson_id, lesson_id]})[0], 400)
            self.assertEqual(self.lead("POST", "/v1/learn/predictions", payload)[1]["status"], "recorded")
            self.assertEqual(self.lead("POST", "/v1/learn/predictions", payload)[1]["status"], "duplicate")
        kind = next(kind for kind in store.learning_view(tenant, "owner")["kinds"] if kind["kind"] == KIND)
        lesson = next(lesson for lesson in kind["lessons"] if lesson["words"] == "Use the house track.")
        self.assertEqual((lesson["at"], lesson["renew_by"], lesson["fire_count"]), ("2026-01-15T12:00:00Z", "2026-02-14", 2))

    def test_legacy_lesson_is_usable_and_remains_untracked(self):
        legacy_kind = "request.design"
        tenant, store, _lesson_id, legacy_id = self.add_lessons(legacy_kind)
        request = self.open_request("renewal-legacy", anchor="github:42#7423", category="design")
        key = f"request:{request['request_id']}"
        payload = {"card_key": key, "choice": "house", "why": "A short title works here.", "lesson_ids": [legacy_id]}
        self.assertEqual(self.lead("POST", "/v1/learn/predictions", payload)[1]["status"], "recorded")
        kind = next(kind for kind in store.learning_view(tenant, "owner")["kinds"] if kind["kind"] == legacy_kind)
        lesson = next(lesson for lesson in kind["lessons"] if lesson["words"] == "Keep the title short.")
        self.assertEqual(lesson, {"words": "Keep the title short.", "meaning": None, "at": "2026-01-15T12:00:00Z"})
