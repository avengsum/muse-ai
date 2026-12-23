import asyncio
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agents import Agent
from fastapi import HTTPException, Response
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import subagents, wrapped_renderer, wrapped_service
from app.auth import CurrentUser
from app.database import Base
from app.models import Notification, ProactiveFeedItem, UserSettings, WrappedReport
from app.routers import tasks as tasks_router, wrapped as wrapped_router


class WrappedTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self):
        self.engine.dispose()

    def test_gmail_required_gate_blocks_when_disconnected(self):
        with (
            patch.object(wrapped_service, "SessionLocal", self.session_factory),
            patch.object(wrapped_service, "get_gmail_connection_status", return_value=(False, {}, None)),
            patch.object(wrapped_service, "_extract_gmail_records") as mock_gmail,
        ):
            res = asyncio.run(wrapped_service.generate_wrapped_for_user("u1"))

        self.assertEqual(res.status, "gmail_not_connected")
        self.assertFalse(res.gmail_connected)
        self.assertIn("Gmail", res.error or "")
        mock_gmail.assert_not_called()

    def test_gmail_analytics_computes_late_night_paneer_meetings_and_focus_streak(self):
        payload = {
            "period_label": "Last 30 Days",
            "sources_used": ["gmail"],
            "sent_count": 14,
            "orders": [
                {"source": "gmail_receipt", "merchant": "Swiggy", "is_food": True, "amount": 5000, "currency": "₹", "hour": 23, "weekday": 1, "date": "2026-12-01", "items_text": "Paneer Butter Masala"},
                {"source": "gmail_receipt", "merchant": "Swiggy", "is_food": True, "amount": 4400, "currency": "₹", "hour": 23, "weekday": 2, "date": "2026-12-02", "items_text": "Kadai Paneer & Naan"},
                {"source": "gmail_receipt", "merchant": "Swiggy", "is_food": True, "amount": 600, "currency": "₹", "hour": 13, "weekday": 3, "date": "2026-12-03", "items_text": "Veg Biryani"},
            ],
            "events": [
                {"summary": "Quick Sync", "weekday": 0, "start_hour": 14.0, "end_hour": 15.0, "duration_min": 60, "attendees_count": 3, "status": "confirmed", "was_rescheduled": False, "looks_async": True, "date": "2026-12-01"},
                {"summary": "Daily Standup", "weekday": 1, "start_hour": 15.0, "end_hour": 16.0, "duration_min": 60, "attendees_count": 4, "status": "confirmed", "was_rescheduled": False, "looks_async": True, "date": "2026-12-02"},
                {"summary": "Friday Call", "weekday": 4, "start_hour": 16.0, "end_hour": 17.0, "duration_min": 60, "attendees_count": 2, "status": "cancelled", "was_rescheduled": True, "looks_async": True, "date": "2026-12-04"},
                {"summary": "Friday Review", "weekday": 4, "start_hour": 17.0, "end_hour": 18.0, "duration_min": 60, "attendees_count": 2, "status": "confirmed", "was_rescheduled": False, "looks_async": False, "date": "2026-12-04"},
            ],
            "emails": [
                {"hour": 23, "weekday": 1, "date": "2026-12-01", "sender_domain": "swiggy.in", "is_calendar_notice": False},
                {"hour": 15, "weekday": 2, "date": "2026-12-02", "sender_domain": "acme.com", "is_calendar_notice": True},
            ],
        }

        metrics = wrapped_service.compute_wrapped_metrics(payload)
        self.assertEqual(metrics["food"]["late_night_spend"], 9400)
        self.assertEqual(metrics["food"]["top_keyword"], "paneer")
        self.assertEqual(metrics["food"]["top_keyword_pct"], 100)
        self.assertEqual(metrics["meetings"]["email_candidate_hours"], 2.0)
        self.assertEqual(metrics["meetings"]["friday_rescheduled_pct"], 50)
        self.assertTrue(metrics["focus"]["best_streak_label"].startswith("9 AM"))
        self.assertEqual(metrics["inbox"]["late_night_emails"], 1)

    def test_e2b_fallback_and_end_to_end_generation_with_currency_masking(self):
        fake_llm_json = json.dumps(
            {
                "persona_title": "Midnight Paneer Architect",
                "persona_subtitle": "Powered by late-night Swiggy and morning focus.",
                "cards": [
                    {
                        "card_type": "late_night_food",
                        "kicker": "LATE NIGHT FUEL",
                        "headline": "You spent ₹9,400 on late-night orders after 11 PM—100% was paneer.",
                        "subtext": "Your kitchen closes at 11 PM, Swiggy doesn't.",
                    }
                ],
            }
        )
        fake_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=AsyncMock(
                        return_value=SimpleNamespace(
                            choices=[SimpleNamespace(message=SimpleNamespace(content=fake_llm_json))]
                        )
                    )
                )
            ),
            close=AsyncMock(),
        )
        fake_orders = [
            {"source": "gmail_receipt", "merchant": "Swiggy", "is_food": True, "amount": 9400, "currency": "₹", "hour": 23, "weekday": 1, "date": "2026-12-01", "items_text": "Paneer Tikka"},
        ]
        fake_emails = [
            {"hour": 11, "weekday": 1, "date": "2026-12-01", "sender_domain": "swiggy.in", "is_calendar_notice": False},
            {"hour": 14, "weekday": 2, "date": "2026-12-02", "sender_domain": "acme.com", "is_calendar_notice": False},
            {"hour": 16, "weekday": 3, "date": "2026-12-03", "sender_domain": "acme.com", "is_calendar_notice": False},
        ]

        with (
            patch.object(wrapped_service, "SessionLocal", self.session_factory),
            patch.object(wrapped_service, "get_gmail_connection_status", return_value=(True, {"gmail": {"connected": True, "account_id": "acc1"}}, object())),
            patch.object(wrapped_service, "_extract_swiggy_orders", return_value=[]),
            patch.object(wrapped_service, "_extract_gmail_records", return_value=(fake_orders, fake_emails, [], 5)),
            patch.object(wrapped_service, "e2b_is_configured", return_value=False),
            patch.object(wrapped_service, "llm_is_configured", return_value=True),
            patch.object(wrapped_service, "create_llm_client", return_value=fake_client),
        ):
            report = asyncio.run(wrapped_service.generate_wrapped_for_user("u-e2b", force=True))

        self.assertEqual(report.status, "ready")
        self.assertEqual(report.computed_in, "local")
        self.assertGreaterEqual(len(report.cards), 3)
        food_card = report.cards[0]
        self.assertIn("₹9,400", food_card.sensitive_amounts)
        self.assertNotIn("9,400", food_card.masked_hero_stat)
        self.assertNotIn("9,400", food_card.masked_headline)
        self.assertIn("100% was paneer", food_card.masked_headline)

    def test_png_renderer_dimensions_blur_diff_and_tenant_isolation(self):
        card = {
            "id": "late_night_food",
            "card_type": "late_night_food",
            "kicker": "LATE NIGHT FUEL",
            "hero_stat": "₹9,400",
            "hero_stat_label": "After 11 PM spend",
            "headline": "You spent ₹9,400 on late-night Swiggy orders after 11 PM—72% was paneer.",
            "subtext": "Peak cravings hit at 11 PM.",
            "theme": "midnight_ember",
            "viz": {"type": "bars", "labels": ["6a", "10a", "2p", "6p", "10p", "11p+"], "values": [0, 1, 0, 2, 1, 8], "highlight_index": 5},
        }
        story_clear = wrapped_renderer.render_wrapped_card_png(card, period_label="Last 30 Days", fmt="story", blur=False)
        story_blur = wrapped_renderer.render_wrapped_card_png(card, period_label="Last 30 Days", fmt="story", blur=True)
        x_png = wrapped_renderer.render_wrapped_card_png(card, period_label="Last 30 Days", fmt="x", blur=True)

        img_story = Image.open(io.BytesIO(story_clear))
        img_x = Image.open(io.BytesIO(x_png))
        self.assertEqual(img_story.size, (1080, 1920))
        self.assertEqual(img_x.size, (1600, 900))
        self.assertNotEqual(story_clear, story_blur)

        with self.session_factory() as db:
            db.add(UserSettings(user_id="owner-1", agent_name="Cooper"))
            db.add(
                WrappedReport(
                    id="rep-1",
                    user_id="owner-1",
                    period_key="last_30d",
                    period_label="Last 30 Days",
                    status="ready",
                    cards_json=json.dumps([card]),
                )
            )
            db.commit()

        with patch.object(wrapped_router, "SessionLocal", self.session_factory):
            with self.assertRaises(HTTPException) as err:
                asyncio.run(
                    wrapped_router.get_wrapped_card_image(
                        "rep-1", 0, "story", False, CurrentUser(id="other-user", email=None)
                    )
                )
            self.assertEqual(err.exception.status_code, 404)

            resp = asyncio.run(
                wrapped_router.get_wrapped_card_image(
                    "rep-1", 0, "story", True, CurrentUser(id="owner-1", email=None)
                )
            )
            self.assertEqual(resp.media_type, "image/png")
            self.assertGreater(len(resp.body), 1000)

    def test_lookback_days_default_and_env_override(self):
        expected_days = wrapped_service.DEFAULT_WRAPPED_LOOKBACK_DAYS
        expected_label = "Last 24 Hours" if expected_days == 1 else f"Last {expected_days} Days"
        with (
            patch.object(wrapped_service, "load_dotenv"),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("WRAPPED_LOOKBACK_DAYS", None)
            key, label, _, _, days = wrapped_service.resolve_period("recent", "Asia/Kolkata")
            self.assertEqual((key, label, days), (f"last_{expected_days}d", expected_label, expected_days))
            empty_resp = wrapped_service.report_to_response(None, gmail_connected=False)
            self.assertEqual((empty_resp.period_key, empty_resp.period_label), (f"last_{expected_days}d", expected_label))

        with (
            patch.object(wrapped_service, "load_dotenv"),
            patch.dict(os.environ, {}, clear=False),
            patch.object(wrapped_service, "DEFAULT_WRAPPED_LOOKBACK_DAYS", 7),
        ):
            os.environ.pop("WRAPPED_LOOKBACK_DAYS", None)
            key, label, _, _, days = wrapped_service.resolve_period("recent", "Asia/Kolkata")
            self.assertEqual((key, label, days), ("last_7d", "Last 7 Days", 7))

        with (
            patch.object(wrapped_service, "load_dotenv"),
            patch.dict(os.environ, {"WRAPPED_LOOKBACK_DAYS": "30"}, clear=False),
        ):
            key, label, _, _, days = wrapped_service.resolve_period("recent", "Asia/Kolkata")
            self.assertEqual((key, label, days), ("last_30d", "Last 30 Days", 30))

        with self.session_factory() as db:
            db.add(WrappedReport(id="old-30d", user_id="u-win", period_key="last_30d", period_label="Last 30 Days", status="ready", cards_json="[]"))
            db.add(WrappedReport(id="old-mo", user_id="u-win", period_key="2026-11", period_label="November 2026", status="ready", cards_json="[]"))
            db.commit()
            with (
                patch.object(wrapped_service, "load_dotenv"),
                patch.dict(os.environ, {"WRAPPED_LOOKBACK_DAYS": "2"}, clear=False),
                patch.object(wrapped_service, "get_gmail_connection_status", return_value=(True, {}, None)),
                patch.object(wrapped_router, "SessionLocal", self.session_factory),
            ):
                resp_obj = Response()
                latest = wrapped_router.read_latest_wrapped(resp_obj, CurrentUser(id="u-win", email=None))
                self.assertEqual((latest.status, latest.period_key), ("empty", "last_2d"))
                self.assertEqual(resp_obj.headers.get("cache-control"), "no-store")

    def test_delete_notification_and_proactive_feed_item_enforces_owner(self):
        with self.session_factory() as db:
            note = Notification(id=101, user_id="owner-1", title="Done", body="Task done", kind="success")
            pro = ProactiveFeedItem(id=202, user_id="owner-1", item_type="alert", priority="medium", title="Update", body="Body", source="gmail")
            db.add_all([note, pro])
            db.commit()

        with patch.object(tasks_router, "SessionLocal", self.session_factory):
            with self.assertRaises(HTTPException) as n_err:
                tasks_router.delete_notification(101, CurrentUser(id="other-user", email=None))
            self.assertEqual(n_err.exception.status_code, 404)

            with self.assertRaises(HTTPException) as p_err:
                tasks_router.delete_proactive_feed_item(202, CurrentUser(id="other-user", email=None))
            self.assertEqual(p_err.exception.status_code, 404)

            self.assertEqual(tasks_router.delete_notification(101, CurrentUser(id="owner-1", email=None)), {"success": True})
            self.assertEqual(tasks_router.delete_proactive_feed_item(202, CurrentUser(id="owner-1", email=None)), {"success": True})

        with self.session_factory() as db:
            self.assertIsNone(db.get(Notification, 101))
            self.assertIsNone(db.get(ProactiveFeedItem, 202))

    def test_wrapped_specialist_registered_in_subagent_system(self):
        supervisor = Agent(name="Cooper", instructions="Supervisor.")
        ctx = SimpleNamespace(timezone="Asia/Kolkata", tool_states={"gmail": {"connected": True}}, browser_handler=None)
        supervisor, specialists = subagents.build_agent_system(supervisor, ctx, model=None)
        self.assertIn("wrapped", specialists)
        handoff_names = {h.tool_name for h in supervisor.handoffs}
        self.assertIn("transfer_to_wrapped_specialist", handoff_names)


if __name__ == "__main__":
    unittest.main()
