import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import composio_service, conversation_service
from app.auth import CurrentUser
from app.database import Base
from app.models import AgentProfile, Tool
from app.routers import integrations
from app.tool_registry import TOOL_ID_BY_TOOLKIT, TOOLS, TOOLS_BY_ID, get_tool


class ComposioRegistryTests(unittest.TestCase):
    def setUp(self):
        composio_service._auth_config_cache["ts"] = 0.0
        composio_service._auth_config_cache["slugs"] = set()
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self):
        composio_service._auth_config_cache["ts"] = 0.0
        composio_service._auth_config_cache["slugs"] = set()
        self.engine.dispose()

    def test_all_requested_toolkits_registered_with_exact_slugs(self):
        expected = {
            "splitwise": "splitwise",
            "googletasks": "googletasks",
            "spotify": "spotify",
            "linkedin": "linkedin",
            "reddit": "reddit",
            "twitter": "twitter",
            "discord": "discord",
            "telegram": "telegram",
        }
        self.assertEqual(len(TOOLS), 17)
        for tool_id, slug in expected.items():
            tool = get_tool(tool_id)
            self.assertEqual(tool.toolkit, slug)
            self.assertEqual(TOOL_ID_BY_TOOLKIT[slug], tool_id)
        self.assertTrue(TOOLS_BY_ID["spotify"].requires_custom_auth)
        self.assertTrue(TOOLS_BY_ID["twitter"].requires_custom_auth)

    def test_custom_auth_toolkits_excluded_until_configured_in_composio(self):
        fake_client = MagicMock()
        fake_client.auth_configs.list.return_value = SimpleNamespace(
            items=[SimpleNamespace(toolkit=SimpleNamespace(slug="gmail"), status="ENABLED")]
        )
        enabled_without_custom = composio_service.get_enabled_session_toolkits(
            fake_client, force_refresh=True
        )
        self.assertIn("splitwise", enabled_without_custom)
        self.assertIn("googletasks", enabled_without_custom)
        self.assertIn("telegram", enabled_without_custom)
        self.assertNotIn("spotify", enabled_without_custom)
        self.assertNotIn("twitter", enabled_without_custom)

        fake_client.auth_configs.list.return_value = SimpleNamespace(
            items=[
                SimpleNamespace(toolkit=SimpleNamespace(slug="spotify"), status="ENABLED"),
                SimpleNamespace(toolkit=SimpleNamespace(slug="twitter"), status="ENABLED"),
            ]
        )
        enabled_with_custom = composio_service.get_enabled_session_toolkits(
            fake_client, force_refresh=True
        )
        self.assertIn("spotify", enabled_with_custom)
        self.assertIn("twitter", enabled_with_custom)

    def test_authorize_tool_guards_unconfigured_custom_auth_and_allows_managed(self):
        fake_session = MagicMock()
        fake_session.authorize.return_value = SimpleNamespace(
            id="ca_123", redirect_url="https://connect.composio.dev/link/abc"
        )
        fake_client = MagicMock()
        fake_client.auth_configs.list.return_value = SimpleNamespace(items=[])

        with patch.object(composio_service, "get_composio_client", return_value=fake_client):
            with self.assertRaisesRegex(ValueError, "custom OAuth Auth Config"):
                composio_service.authorize_tool(fake_session, "spotify", "https://example.com/cb")
            fake_session.authorize.assert_not_called()

            res = composio_service.authorize_tool(fake_session, "telegram", "https://example.com/cb")
            self.assertEqual(res["request_id"], "ca_123")
            fake_session.authorize.assert_called_once_with(
                "telegram", callback_url="https://example.com/cb"
            )

    def test_get_agent_session_upgrades_legacy_v9_prefix(self):
        fake_new_session = SimpleNamespace(session_id="trs_upgraded")
        with self.session_factory() as db:
            db.add(AgentProfile(user_id="user-1", composio_session_id="v9:trs_old"))
            db.commit()

        with (
            patch.object(conversation_service, "composio_is_configured", return_value=True),
            patch.object(
                conversation_service,
                "get_session_version_tag",
                return_value="v17-deadbeef",
            ),
            patch.object(
                conversation_service,
                "create_composio_session",
                return_value=fake_new_session,
            ) as mock_create,
        ):
            with self.session_factory() as db:
                session = conversation_service.get_agent_session(db, "user-1")
                self.assertEqual(session.session_id, "trs_upgraded")
                mock_create.assert_called_once_with("user-1")
                refreshed = db.get(AgentProfile, "user-1")
                self.assertEqual(refreshed.composio_session_id, "v17-deadbeef:trs_upgraded")

    def test_destructive_tool_classification_for_new_apps(self):
        self.assertTrue(composio_service.is_destructive_composio_tool("SPLITWISE_CREATE_EXPENSE"))
        self.assertTrue(composio_service.is_destructive_composio_tool("GOOGLETASKS_CLEAR_TASKS"))
        self.assertTrue(composio_service.is_destructive_composio_tool("TELEGRAM_SEND_MESSAGE"))
        self.assertTrue(composio_service.is_destructive_composio_tool("SPOTIFY_ADD_ITEMS_TO_PLAYLIST"))
        self.assertTrue(composio_service.is_destructive_composio_tool("TWITTER_CREATE_DM_CONVERSATION"))
        self.assertFalse(composio_service.is_destructive_composio_tool("SPLITWISE_GET_EXPENSES"))
        self.assertFalse(composio_service.is_destructive_composio_tool("GOOGLETASKS_GET_TASK"))
        self.assertFalse(composio_service.is_destructive_composio_tool("TELEGRAM_GET_CHAT"))
        self.assertFalse(composio_service.is_destructive_composio_tool("REDDIT_GET"))

    def test_get_tools_hides_unconfigured_custom_auth_tools_until_enabled(self):
        with self.session_factory() as db:
            for t in TOOLS:
                db.add(Tool(id=t.id, name=t.name, description=t.description, icon=t.icon, color=t.color))
            db.commit()

        fake_client = MagicMock()
        fake_client.auth_configs.list.return_value = SimpleNamespace(items=[])
        with (
            patch.object(integrations, "SessionLocal", self.session_factory),
            patch.object(integrations, "composio_is_configured", return_value=True),
            patch.object(composio_service, "composio_is_configured", return_value=True),
            patch.object(composio_service, "get_composio_client", return_value=fake_client),
            patch.object(integrations, "get_agent_session", return_value=MagicMock()),
            patch.object(integrations, "get_tool_states", return_value={}),
        ):
            visible = integrations.get_tools(CurrentUser(id="u1", email=None))
            ids = {item.id for item in visible}
            self.assertEqual(len(ids), 15)
            self.assertNotIn("spotify", ids)
            self.assertNotIn("twitter", ids)
            self.assertIn("splitwise", ids)
            self.assertIn("googletasks", ids)
            self.assertIn("telegram", ids)

            composio_service._auth_config_cache["ts"] = 0.0
            fake_client.auth_configs.list.return_value = SimpleNamespace(
                items=[SimpleNamespace(toolkit=SimpleNamespace(slug="spotify"), status="ENABLED")]
            )
            visible_after = integrations.get_tools(CurrentUser(id="u1", email=None))
            ids_after = {item.id for item in visible_after}
            self.assertEqual(len(ids_after), 16)
            self.assertIn("spotify", ids_after)
            self.assertNotIn("twitter", ids_after)


if __name__ == "__main__":
    unittest.main()
