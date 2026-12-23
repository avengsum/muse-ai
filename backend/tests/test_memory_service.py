import asyncio
import json
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import memory_service
from app.database import Base
from app.models import UserMemory


class MemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine)

    def tearDown(self):
        self.engine.dispose()

    def run_extractor(self, content, messages):
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=AsyncMock(return_value=response))
            ),
            close=AsyncMock(),
        )
        with (
            patch.object(memory_service, "SessionLocal", self.session_factory),
            patch.object(memory_service, "create_llm_client", return_value=client),
            patch.object(memory_service, "get_llm_model_name", return_value="gemini-test"),
            patch.object(memory_service, "get_llm_provider", return_value="gemini"),
        ):
            asyncio.run(
                memory_service.extract_and_persist_memories("user-1", messages)
            )
        return client

    def test_saves_and_deduplicates_gemini_memories(self):
        response = json.dumps(
            {
                "has_memories": True,
                "memories": [
                    {
                        "category": "dietary",
                        "fact": "Prefers vegetarian food",
                        "action": "add",
                        "importance": 5,
                    }
                ],
            }
        )
        messages = [{"role": "user", "content": "I prefer vegetarian food."}]

        client = self.run_extractor(response, messages)
        self.run_extractor(response, messages)

        request = client.chat.completions.create.await_args.kwargs
        self.assertEqual(
            request["response_format"]["type"],
            "json_schema",
        )
        self.assertTrue(request["response_format"]["json_schema"]["strict"])

        with self.session_factory() as database:
            memories = database.scalars(select(UserMemory)).all()

        self.assertEqual(len(memories), 1)
        self.assertEqual(memories[0].importance, 5)

    def test_updates_and_deactivates_superseded_fact(self):
        self.run_extractor(
            json.dumps(
                {
                    "has_memories": True,
                    "memories": [
                        {
                            "category": "location",
                            "fact": "Lives in Indiranagar",
                            "action": "add",
                        }
                    ],
                }
            ),
            [{"role": "user", "content": "I live in Indiranagar."}],
        )
        self.run_extractor(
            json.dumps(
                {
                    "has_memories": True,
                    "memories": [
                        {
                            "category": "location",
                            "fact": "Lives in Koramangala",
                            "action": "update",
                            "supersedes": "Indiranagar",
                        }
                    ],
                }
            ),
            [{"role": "user", "content": "I moved to Koramangala."}],
        )

        with self.session_factory() as database:
            memories = database.scalars(
                select(UserMemory).order_by(UserMemory.id)
            ).all()

        self.assertEqual(len(memories), 2)
        self.assertFalse(memories[0].is_active)
        self.assertTrue(memories[1].is_active)

    def test_pinned_constraints_and_relevance_survive_past_25_work_memories(self):
        base = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
        with self.session_factory() as db:
            db.add(
                UserMemory(
                    user_id="u-mem",
                    category="dietary",
                    fact="Allergic to peanuts and strictly vegetarian",
                    importance=2,
                    is_active=True,
                    updated_at=base - timedelta(days=30),
                )
            )
            db.add(
                UserMemory(
                    user_id="u-mem",
                    category="preference",
                    fact="All budgets must be in Indian Rupees (₹)",
                    importance=3,
                    is_active=True,
                    updated_at=base - timedelta(days=20),
                )
            )
            db.add(
                UserMemory(
                    user_id="u-mem",
                    category="personal",
                    fact="Favorite sport is cricket",
                    importance=1,
                    is_active=True,
                    updated_at=base - timedelta(days=15),
                )
            )
            for idx in range(26):
                db.add(
                    UserMemory(
                        user_id="u-mem",
                        category="work",
                        fact=f"Work sprint update #{idx}",
                        importance=5,
                        is_active=True,
                        updated_at=base + timedelta(minutes=idx),
                    )
                )
            db.commit()

            ctx_default = memory_service.get_user_memory_context(db, "u-mem")
            self.assertIn("Allergic to peanuts and strictly vegetarian", ctx_default)
            self.assertIn("All budgets must be in Indian Rupees (₹)", ctx_default)
            self.assertNotIn("Favorite sport is cricket", ctx_default)

            ctx_cricket = memory_service.get_user_memory_context(
                db,
                "u-mem",
                query="Check India cricket match score",
            )
            self.assertIn("Allergic to peanuts and strictly vegetarian", ctx_cricket)
            self.assertIn("Favorite sport is cricket", ctx_cricket)

    def test_window_ten_near_dedup_and_category_scoped_update(self):
        with self.session_factory() as db:
            db.add(
                UserMemory(
                    user_id="user-1",
                    category="work",
                    fact="Office is near Indiranagar Metro",
                    importance=3,
                    is_active=True,
                )
            )
            db.add(
                UserMemory(
                    user_id="user-1",
                    category="location",
                    fact="Lives in Indiranagar",
                    importance=4,
                    is_active=True,
                )
            )
            db.add(
                UserMemory(
                    user_id="user-1",
                    category="preference",
                    fact="Preferred contact email: dev@cooper.ai",
                    importance=4,
                    is_active=True,
                )
            )
            db.commit()

        messages = [
            {"role": "user", "content": f"Turn {i}: remembered constraint alpha"}
            for i in range(8)
        ]
        client = self.run_extractor(
            json.dumps(
                {
                    "has_memories": True,
                    "memories": [
                        {
                            "category": "preference",
                            "fact": "The user's preferred contact email is dev@cooper.ai.",
                            "action": "add",
                            "supersedes": None,
                            "importance": 5,
                        },
                        {
                            "category": "location",
                            "fact": "Lives in Koramangala",
                            "action": "update",
                            "supersedes": "Indiranagar",
                            "importance": 4,
                        },
                    ],
                }
            ),
            messages,
        )

        sent_prompt = client.chat.completions.create.await_args.kwargs["messages"][1]["content"]
        self.assertIn("Turn 0: remembered constraint alpha", sent_prompt)
        self.assertIn("EXISTING ACTIVE MEMORIES:", sent_prompt)

        with self.session_factory() as db:
            rows = db.scalars(select(UserMemory).order_by(UserMemory.id)).all()

        by_fact = {r.fact: r for r in rows}
        self.assertTrue(by_fact["Office is near Indiranagar Metro"].is_active)
        self.assertFalse(by_fact["Lives in Indiranagar"].is_active)
        self.assertTrue(by_fact["Lives in Koramangala"].is_active)
        self.assertNotIn("The user's preferred contact email is dev@cooper.ai.", by_fact)
        self.assertEqual(by_fact["Preferred contact email: dev@cooper.ai"].importance, 5)


if __name__ == "__main__":
    unittest.main()
