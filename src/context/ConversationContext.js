import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";
import AsyncStorage from "@react-native-async-storage/async-storage";
import {
  getSettings,
  saveSettings,
} from "../services/api";
import { DEFAULT_AVATAR_ID } from "../constants/avatars";

const ACTIVE_CONVERSATION_STORAGE_KEY = "cooper_active_conversation_id";
const AVATAR_STORAGE_KEY = "cooper_avatar_id";
const ConversationContext = createContext(null);

export function ConversationProvider({ children }) {
  const [conversationId, setConversationIdState] = useState(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [messageRefreshKey, setMessageRefreshKey] = useState(0);
  const [agentName, setAgentName] = useState("Cooper");
  const [accentColor, setAccentColor] = useState("#2563EB");
  const [agentAvatar, setAgentAvatar] = useState(DEFAULT_AVATAR_ID);
  const [isAgentResponding, setIsAgentResponding] = useState(false);
  const [notificationsEnabled, setNotificationsEnabled] = useState(true);

  useEffect(() => {
    let active = true;

    // Restore last active conversation across OAuth redirects / reloads
    AsyncStorage.getItem(ACTIVE_CONVERSATION_STORAGE_KEY)
      .then((savedId) => {
        if (active && savedId) {
          setConversationIdState((current) => current || savedId);
        }
      })
      .catch(() => {});

    AsyncStorage.getItem(AVATAR_STORAGE_KEY)
      .then((savedAvatar) => {
        if (active && savedAvatar) {
          setAgentAvatar(savedAvatar);
        }
      })
      .catch(() => {});

    getSettings()
      .then((settings) => {
        if (active) {
          setAgentName(settings.agent_name);
          setAccentColor(settings.accent_color);
          setNotificationsEnabled(settings.notifications_enabled);
          if (settings.avatar_id) {
            setAgentAvatar(settings.avatar_id);
            AsyncStorage.setItem(AVATAR_STORAGE_KEY, String(settings.avatar_id)).catch(() => {});
          }
        }
      })
      .catch(() => {});

    return () => {
      active = false;
    };
  }, []);

  const setConversationId = useCallback((nextId) => {
    setConversationIdState(nextId);
    if (nextId) {
      AsyncStorage.setItem(ACTIVE_CONVERSATION_STORAGE_KEY, String(nextId)).catch(
        () => {}
      );
    } else {
      AsyncStorage.removeItem(ACTIVE_CONVERSATION_STORAGE_KEY).catch(() => {});
    }
  }, []);

  function refreshConversations() {
    setRefreshKey((currentKey) => currentKey + 1);
  }

  function refreshMessages() {
    setMessageRefreshKey((currentKey) => currentKey + 1);
  }

  async function updateSettings(changes) {
    const nextAvatar = changes.avatar_id ?? agentAvatar;
    const settings = await saveSettings({
      agent_name: changes.agent_name ?? agentName,
      accent_color: changes.accent_color ?? accentColor,
      avatar_id: nextAvatar,
      notifications_enabled:
        changes.notifications_enabled ?? notificationsEnabled,
    });
    setAgentName(settings.agent_name);
    setAccentColor(settings.accent_color);
    const resolvedAvatar = settings.avatar_id || nextAvatar;
    setAgentAvatar(resolvedAvatar);
    AsyncStorage.setItem(AVATAR_STORAGE_KEY, String(resolvedAvatar)).catch(() => {});
    setNotificationsEnabled(settings.notifications_enabled);
    return settings;
  }

  return (
    <ConversationContext.Provider
      value={{
        conversationId,
        setConversationId,
        refreshKey,
        refreshConversations,
        messageRefreshKey,
        refreshMessages,
        agentName,
        accentColor,
        agentAvatar,
        isAgentResponding,
        setIsAgentResponding,
        notificationsEnabled,
        updateSettings,
      }}
    >
      {children}
    </ConversationContext.Provider>
  );
}

export function useConversation() {
  const context = useContext(ConversationContext);

  if (!context) {
    throw new Error(
      "useConversation must be used inside ConversationProvider"
    );
  }

  return context;
}