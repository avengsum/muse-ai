from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    id: str
    toolkit: str
    name: str
    description: str
    icon: str
    color: str
    requires_custom_auth: bool = False


TOOLS = (
    ToolDefinition(
        "gmail",
        "gmail",
        "Gmail",
        "Read, search, and send emails",
        "mail-outline",
        "#EA4335",
    ),
    ToolDefinition(
        "calendar",
        "googlecalendar",
        "Google Calendar",
        "Create and manage daily events",
        "calendar-outline",
        "#4285F4",
    ),
    ToolDefinition(
        "drive",
        "googledrive",
        "Google Drive",
        "Search, read, and organize files in Drive",
        "folder-open-outline",
        "#0F9D58",
    ),
    ToolDefinition(
        "docs",
        "googledocs",
        "Google Docs",
        "Create, read, and edit documents & notes",
        "document-text-outline",
        "#2563EB",
    ),
    ToolDefinition(
        "sheets",
        "googlesheets",
        "Google Sheets",
        "Track expenses, budgets, and spreadsheets",
        "grid-outline",
        "#10B981",
    ),
    ToolDefinition(
        "youtube",
        "youtube",
        "YouTube",
        "Search videos, channels, and playlists",
        "logo-youtube",
        "#FF0000",
    ),
    ToolDefinition(
        "slack",
        "slack",
        "Slack",
        "Read channels and send workspace messages",
        "chatbubbles-outline",
        "#4A154B",
    ),
    ToolDefinition(
        "notion",
        "notion",
        "Notion",
        "Manage notes, pages, and databases",
        "book-outline",
        "#1E2022",
    ),
    ToolDefinition(
        "github",
        "github",
        "GitHub",
        "Review repositories, issues, and PRs",
        "logo-github",
        "#24292E",
    ),
    ToolDefinition(
        "splitwise",
        "splitwise",
        "Splitwise",
        "Split bills and track shared expenses",
        "receipt-outline",
        "#1CC29F",
    ),
    ToolDefinition(
        "googletasks",
        "googletasks",
        "Google Tasks",
        "Create and manage to-do lists and tasks",
        "checkbox-outline",
        "#4285F4",
    ),
    ToolDefinition(
        "spotify",
        "spotify",
        "Spotify",
        "Search music and manage playlists & playback",
        "musical-notes-outline",
        "#1DB954",
        requires_custom_auth=True,
    ),
    ToolDefinition(
        "linkedin",
        "linkedin",
        "LinkedIn",
        "Manage profile posts and network updates",
        "logo-linkedin",
        "#0A66C2",
    ),
    ToolDefinition(
        "reddit",
        "reddit",
        "Reddit",
        "Browse posts, subreddits, and discussions",
        "logo-reddit",
        "#FF4500",
    ),
    ToolDefinition(
        "twitter",
        "twitter",
        "X (Twitter)",
        "Read posts, bookmarks, and publish updates",
        "logo-twitter",
        "#1D9BF0",
        requires_custom_auth=True,
    ),
    ToolDefinition(
        "discord",
        "discord",
        "Discord",
        "Connect Discord servers, messages, and channels",
        "logo-discord",
        "#5865F2",
    ),
    ToolDefinition(
        "telegram",
        "telegram",
        "Telegram",
        "Send messages and manage chats via a bot",
        "paper-plane-outline",
        "#26A5E4",
    ),
)

TOOLS_BY_ID = {tool.id: tool for tool in TOOLS}
TOOL_ID_BY_TOOLKIT = {tool.toolkit.lower(): tool.id for tool in TOOLS}


def get_tool(tool_id: str) -> ToolDefinition:
    try:
        return TOOLS_BY_ID[tool_id]
    except KeyError as error:
        raise ValueError(f"Unsupported tool: {tool_id}") from error