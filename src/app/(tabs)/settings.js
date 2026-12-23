import { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  View,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import * as Linking from "expo-linking";
import { router, useFocusEffect } from "expo-router";

import { useAuth } from "../../context/AuthContext";
import { useConversation } from "../../context/ConversationContext";
import { useAppTheme } from "../../context/ThemeContext";
import {
  deleteUserMemory,
  getSettings,
  getUserMemories,
} from "../../services/api";
import AppearanceModal from "../../components/AppearanceModal";

const SUPPORT_EMAIL = "sy710481@gmail.com";

const settings = [
  {
    id: "tools",
    icon: "extension-puzzle-outline",
    title: "Tools & connections",
    subtitle: "Connect Gmail, Calendar, Slack, and more",
  },
  {
    id: "billing",
    icon: "card-outline",
    title: "Plans and billing",
    subtitle: "Free plan • Manage your subscription",
  },
  {
    id: "notifications",
    icon: "notifications-outline",
    title: "Notifications",
    subtitle: "Control reminders and alerts",
  },
  {
    id: "appearance",
    icon: "color-palette-outline",
    title: "Appearance",
    subtitle: "Theme and display preferences",
  },
  {
    id: "help",
    icon: "help-circle-outline",
    title: "Help and feedback",
    subtitle: "Get support or report a problem",
  },
];

const CATEGORY_STYLES = {
  dietary: { bg: "#ECFDF5", text: "#059669" },
  location: { bg: "#EFF6FF", text: "#2563EB" },
  preference: { bg: "#F5F3FF", text: "#7C3AED" },
  work: { bg: "#FFFBEB", text: "#D97706" },
  personal: { bg: "#FFF1F2", text: "#E11D48" },
};

function normalizeQuotaStatus(value) {
  if (!value || value.limit_enabled !== true) {
    return null;
  }

  const limit = Math.max(0, Number(value.questions_limit) || 0);
  const used = Math.min(limit, Math.max(0, Number(value.questions_used) || 0));
  const remaining = Math.max(
    0,
    Number.isFinite(Number(value.questions_remaining))
      ? Number(value.questions_remaining)
      : limit - used
  );
  const percentUsed = Math.min(
    100,
    Math.max(
      0,
      Number.isFinite(Number(value.percent_used))
        ? Number(value.percent_used)
        : limit > 0
          ? Math.round((used / limit) * 100)
          : 0
    )
  );

  return { limit, used, remaining, percentUsed };
}

export default function SettingsScreen() {
  const { signOut } = useAuth();
  const {
    agentName = "Cooper",
    notificationsEnabled = true,
    setConversationId,
    updateSettings,
  } = useConversation();
  const {
    colors,
    resolvedTheme,
    themePreference,
  } = useAppTheme();

  const [memories, setMemories] = useState([]);
  const [isLoadingMemories, setIsLoadingMemories] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [deletingId, setDeletingId] = useState(null);
  const [memoryError, setMemoryError] = useState("");
  const [appearanceVisible, setAppearanceVisible] = useState(false);
  const [infoModal, setInfoModal] = useState(null);
  const [copiedEmail, setCopiedEmail] = useState(false);
  const [quotaStatus, setQuotaStatus] = useState(null);
  const [savingNotifications, setSavingNotifications] = useState(false);

  const appearanceSubtitle =
    themePreference === "system"
      ? `System (${resolvedTheme})`
      : themePreference === "dark"
        ? "Dark"
        : "Light";

  const loadMemories = useCallback(async (showSpinner = false) => {
    if (showSpinner) {
      setIsLoadingMemories(true);
    }
    setMemoryError("");

    try {
      const data = await getUserMemories();
      setMemories(Array.isArray(data) ? data : []);
    } catch (error) {
      setMemoryError(error.message || "Could not load memories");
    } finally {
      setIsLoadingMemories(false);
    }
  }, []);

  const loadQuotaStatus = useCallback(async () => {
    try {
      const data = await getSettings();
      setQuotaStatus(normalizeQuotaStatus(data && data.quota));
    } catch {
      setQuotaStatus(null);
    }
  }, []);

  const handleRefresh = useCallback(async () => {
    setIsRefreshing(true);
    await Promise.all([loadMemories(false), loadQuotaStatus()]);
    setIsRefreshing(false);
  }, [loadMemories, loadQuotaStatus]);

  useEffect(() => {
    const initialLoad = setTimeout(() => loadMemories(true), 0);
    return () => clearTimeout(initialLoad);
  }, [loadMemories]);

  useFocusEffect(
    useCallback(() => {
      loadQuotaStatus();
    }, [loadQuotaStatus])
  );

  function handleBinPress(memory) {
    // Web confirmation dialog
    if (Platform.OS === "web") {
      const confirmed = window.confirm(
        `Are you sure you want to delete this memory?\n\n"${memory.fact}"`
      );
      if (confirmed) {
        performDeleteMemory(memory.id);
      }
      return;
    }

    // Native iOS / Android "Are you sure?" popup
    Alert.alert(
      "Are you sure?",
      `Do you want ${agentName} to forget this memory?\n\n"${memory.fact}"`,
      [
        {
          text: "Cancel",
          style: "cancel",
        },
        {
          text: "Delete",
          style: "destructive",
          onPress: () => performDeleteMemory(memory.id),
        },
      ],
      { cancelable: true }
    );
  }

  async function performDeleteMemory(memoryId) {
    if (deletingId !== null) {
      return;
    }

    setDeletingId(memoryId);
    setMemoryError("");

    try {
      await deleteUserMemory(memoryId);
      setMemories((current) =>
        current.filter((item) => item.id !== memoryId)
      );
    } catch (error) {
      const msg = error.message || "Could not delete memory";
      if (Platform.OS === "web") {
        window.alert(msg);
      } else {
        Alert.alert("Delete failed", msg);
      }
    } finally {
      setDeletingId(null);
    }
  }

  function showNotice(title, message) {
    if (Platform.OS === "web") {
      window.alert(`${title}\n\n${message}`);
      return;
    }
    Alert.alert(title, message);
  }

  async function handleToggleNotifications(nextValue) {
    if (savingNotifications) {
      return;
    }
    setSavingNotifications(true);
    try {
      await updateSettings({ notifications_enabled: nextValue });
    } catch (error) {
      showNotice(
        "Could not update notifications",
        error?.message || "Please try again."
      );
    } finally {
      setSavingNotifications(false);
    }
  }

  async function handleHelpPress() {
    const subject = encodeURIComponent("Cooper AI Support & Feedback");
    const mailUrl = `mailto:${SUPPORT_EMAIL}?subject=${subject}`;
    const gmailWebUrl = `https://mail.google.com/mail/?view=cm&fs=1&to=${encodeURIComponent(SUPPORT_EMAIL)}&su=${subject}`;

    if (Platform.OS === "web") {
      const isAndroidBrowser =
        typeof navigator !== "undefined" && /android/i.test(navigator.userAgent || "");
      if (isAndroidBrowser) {
        try {
          await Linking.openURL(mailUrl);
          return;
        } catch {
          // Fall through to Gmail web compose
        }
      }
      if (typeof window !== "undefined") {
        window.open(gmailWebUrl, "_blank", "noopener,noreferrer");
        return;
      }
      await Linking.openURL(gmailWebUrl);
      return;
    }

    if (Platform.OS === "ios") {
      try {
        await Linking.openURL(`googlegmail://co?to=${encodeURIComponent(SUPPORT_EMAIL)}&subject=${subject}`);
        return;
      } catch {
        // Fall back to default mail client
      }
    }

    try {
      await Linking.openURL(mailUrl);
    } catch {
      try {
        await Linking.openURL(gmailWebUrl);
      } catch {
        showNotice("Help and feedback", `Email support at ${SUPPORT_EMAIL}.`);
      }
    }
  }

  async function handleCopyEmail() {
    try {
      if (Platform.OS === "web" && navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(SUPPORT_EMAIL);
        setCopiedEmail(true);
        setTimeout(() => setCopiedEmail(false), 2000);
      }
    } catch {
      // Ignore clipboard failures
    }
  }

  async function handleSignOut() {
    try {
      setConversationId(null);
      await signOut();
    } catch (error) {
      console.warn(error);
    }
  }

  return (
    <>
      <ScrollView
      style={[styles.container, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      showsVerticalScrollIndicator={false}
      refreshControl={
        <RefreshControl
          refreshing={isRefreshing}
          tintColor={colors.primary}
          colors={[colors.primary]}
          onRefresh={handleRefresh}
        />
      }
    >
      <Text style={[styles.title, { color: colors.text }]}>Settings</Text>

      {quotaStatus && (
        <View
          style={[
            styles.planCard,
            {
              backgroundColor: colors.surfaceSecondary,
              borderColor: colors.border,
            },
          ]}
        >
          <View style={styles.planHeader}>
            <View>
              <Text style={[styles.planLabel, { color: colors.primary }]}>CURRENT PLAN</Text>
              <Text style={[styles.planName, { color: colors.text }]}>Free plan</Text>
            </View>

            <Text style={[styles.percent, { color: colors.textSecondary }]}>
              {quotaStatus.percentUsed}% used
            </Text>
          </View>

          <View
            style={[styles.progressBackground, { backgroundColor: colors.border }]}
          >
            <View
              style={[
                styles.progress,
                {
                  width: `${quotaStatus.percentUsed}%`,
                  backgroundColor: colors.primary,
                },
              ]}
            />
          </View>

          <Text style={[styles.remaining, { color: colors.textSecondary }]}>
            {quotaStatus.remaining} of {quotaStatus.limit} questions remaining
          </Text>
        </View>
      )}

      <Text style={[styles.sectionLabel, { color: colors.textMuted }]}>ACCOUNT</Text>

      <View style={[styles.settingsGroup, { borderColor: colors.border }]}>
        {settings.map((item) => (
          <Pressable
            key={item.id}
            style={({ pressed }) => [
              styles.settingRow,
              {
                backgroundColor: colors.surface,
                borderBottomColor: colors.divider,
              },
              pressed && { backgroundColor: colors.pressed },
            ]}
            onPress={() => {
              if (item.id === "tools") {
                router.push("/tools");
                return;
              }

              if (item.id === "billing") {
                setInfoModal("billing");
                return;
              }

              if (item.id === "notifications") {
                handleToggleNotifications(!notificationsEnabled);
                return;
              }

              if (item.id === "appearance") {
                setAppearanceVisible(true);
                return;
              }

              if (item.id === "help") {
                setCopiedEmail(false);
                setInfoModal("help");
              }
            }}
          >
            <View
              style={[
                styles.iconContainer,
                { backgroundColor: colors.surfaceTertiary },
              ]}
            >
              <Ionicons name={item.icon} size={21} color={colors.text} />
            </View>

            <View style={styles.settingText}>
              <Text style={[styles.settingTitle, { color: colors.text }]}>{item.title}</Text>
              <Text style={[styles.settingSubtitle, { color: colors.textMuted }]}>
                {item.id === "appearance"
                  ? appearanceSubtitle
                  : item.id === "notifications"
                    ? notificationsEnabled
                      ? "Enabled • Alerts and reminders on"
                      : "Disabled • Alerts and reminders off"
                    : item.subtitle}
              </Text>
            </View>

            {item.id === "notifications" ? (
              <Switch
                value={Boolean(notificationsEnabled)}
                onValueChange={handleToggleNotifications}
                disabled={savingNotifications}
                trackColor={{ false: colors.border, true: "#93C5FD" }}
                thumbColor={notificationsEnabled ? colors.primary : colors.surfaceSecondary}
              />
            ) : (
              <Ionicons name="chevron-forward" size={18} color={colors.textMuted} />
            )}
          </Pressable>
        ))}
      </View>

      {/* MEMORIES SECTION */}
      <View style={styles.memoriesHeader}>
        <View style={{ flex: 1 }}>
          <Text style={[styles.sectionLabel, { color: colors.textMuted }]}>
            SAVED MEMORIES ({memories.length})
          </Text>
          <Text style={[styles.memoriesSubtitle, { color: colors.textSecondary }]}>
            Things {agentName} remembers from your chats
          </Text>
        </View>

        <Pressable
          style={({ pressed }) => [
            styles.refreshButton,
            {
              backgroundColor: colors.surfaceSecondary,
              borderColor: colors.border,
            },
            pressed && { backgroundColor: colors.pressed },
          ]}
          onPress={() => loadMemories(true)}
        >
          <Ionicons name="refresh-outline" size={17} color={colors.textSecondary} />
        </Pressable>
      </View>

      {Boolean(memoryError) && (
        <Text style={styles.errorText}>{memoryError}</Text>
      )}

      {isLoadingMemories ? (
        <View
          style={[
            styles.emptyMemoriesBox,
            { backgroundColor: colors.surfaceSecondary, borderColor: colors.border },
          ]}
        >
          <ActivityIndicator size="small" color={colors.primary} />
          <Text style={[styles.emptyMemoriesSub, { color: colors.textSecondary }]}>Loading memories...</Text>
        </View>
      ) : memories.length === 0 ? (
        <View
          style={[
            styles.emptyMemoriesBox,
            { backgroundColor: colors.surfaceSecondary, borderColor: colors.border },
          ]}
        >
          <Ionicons name="sparkles-outline" size={24} color={colors.textMuted} />
          <Text style={[styles.emptyMemoriesTitle, { color: colors.text }]}>No memories yet</Text>
          <Text style={[styles.emptyMemoriesSub, { color: colors.textSecondary }]}>
            Tell {agentName} your dietary preferences, favorite places, or work
            habits in chat and they will appear here.
          </Text>
        </View>
      ) : (
        <View
          style={[
            styles.memoriesList,
            { backgroundColor: colors.surface, borderColor: colors.border },
          ]}
        >
          {memories.map((memory, index) => {
            const categoryKey = String(
              memory.category || "preference"
            ).toLowerCase();
            const badgeStyle = CATEGORY_STYLES[categoryKey] || {
              bg: "#F1F5F9",
              text: "#475569",
            };
            const isDeleting = deletingId === memory.id;

            return (
              <View
                key={String(memory.id)}
                style={[
                  styles.memoryItem,
                  { borderBottomColor: colors.divider },
                  index === memories.length - 1 && { borderBottomWidth: 0 },
                ]}
              >
                <View style={styles.memoryInfo}>
                  <View
                    style={[
                      styles.categoryBadge,
                      { backgroundColor: badgeStyle.bg },
                    ]}
                  >
                    <Text
                      style={[
                        styles.categoryText,
                        { color: badgeStyle.text },
                      ]}
                    >
                      {categoryKey.toUpperCase()}
                    </Text>
                  </View>

                  <Text style={[styles.memoryFact, { color: colors.text }]}>{memory.fact}</Text>
                </View>

                <Pressable
                  style={({ pressed }) => [
                    styles.binButton,
                    { backgroundColor: colors.dangerSoft },
                    pressed && styles.binButtonPressed,
                  ]}
                  onPress={() => handleBinPress(memory)}
                  disabled={isDeleting}
                  hitSlop={8}
                >
                  {isDeleting ? (
                    <ActivityIndicator size="small" color={colors.danger} />
                  ) : (
                    <Ionicons
                      name="trash-outline"
                      size={19}
                      color={colors.danger}
                    />
                  )}
                </Pressable>
              </View>
            );
          })}
        </View>
      )}

      <Pressable
        style={[styles.signOutButton, { backgroundColor: colors.dangerSoft }]}
        onPress={handleSignOut}
      >
        <Ionicons name="log-out-outline" size={20} color={colors.danger} />
        <Text style={[styles.signOutText, { color: colors.danger }]}>Sign out</Text>
      </Pressable>
      </ScrollView>

      <AppearanceModal
        visible={appearanceVisible}
        onClose={() => setAppearanceVisible(false)}
      />

      <Modal
        visible={Boolean(infoModal)}
        transparent
        animationType="fade"
        onRequestClose={() => setInfoModal(null)}
        statusBarTranslucent
      >
        <View style={[styles.modalOverlay, { backgroundColor: colors.overlay }]}>
          <Pressable style={StyleSheet.absoluteFill} onPress={() => setInfoModal(null)} />
          <View
            style={[
              styles.modalSheet,
              { backgroundColor: colors.elevated, borderColor: colors.border },
            ]}
          >
            <View style={styles.modalHeader}>
              <Text style={[styles.modalTitle, { color: colors.text }]}>
                {infoModal === "billing" ? "Plans and billing" : "Help and feedback"}
              </Text>
              <Pressable
                style={[styles.modalClose, { backgroundColor: colors.surfaceTertiary }]}
                onPress={() => setInfoModal(null)}
              >
                <Ionicons name="close" size={20} color={colors.text} />
              </Pressable>
            </View>

            {infoModal === "billing" ? (
              <>
                <View
                  style={[
                    styles.modalBox,
                    { backgroundColor: colors.primarySoft, borderColor: colors.primary },
                  ]}
                >
                  <Text style={[styles.planLabel, { color: colors.primary }]}>CURRENT PLAN</Text>
                  <Text style={[styles.modalBoxTitle, { color: colors.text }]}>Free Plan</Text>
                  <Text style={[styles.modalBoxText, { color: colors.textSecondary }]}>
                    You are currently on the Free plan.
                    {quotaStatus
                      ? ` (${quotaStatus.remaining} of ${quotaStatus.limit} questions remaining)`
                      : ""}
                  </Text>
                </View>

                <View
                  style={[
                    styles.modalBox,
                    { backgroundColor: colors.surface, borderColor: colors.border },
                  ]}
                >
                  <Text style={[styles.modalBoxTitle, { color: colors.text }]}>
                    Paid Plan • Coming Soon
                  </Text>
                  <Text style={[styles.modalBoxText, { color: colors.textSecondary }]}>
                    Paid plans with higher usage limits, more background watches, and priority runs are coming soon.
                  </Text>
                </View>

                <Pressable
                  style={[styles.modalPrimaryBtn, { backgroundColor: colors.primary }]}
                  onPress={() => setInfoModal(null)}
                >
                  <Text style={styles.modalPrimaryBtnText}>Got it</Text>
                </Pressable>
              </>
            ) : (
              <>
                <Text style={[styles.modalBoxText, { color: colors.textSecondary, marginTop: 0 }]}>
                  Need support, spotted a bug, or want to share feedback? Reach out directly by email:
                </Text>

                <View
                  style={[
                    styles.emailBox,
                    { backgroundColor: colors.surface, borderColor: colors.border },
                  ]}
                >
                  <Ionicons name="mail-outline" size={19} color={colors.primary} />
                  <Text selectable style={[styles.emailText, { color: colors.text }]}>
                    {SUPPORT_EMAIL}
                  </Text>
                  {Platform.OS === "web" ? (
                    <Pressable
                      style={[styles.copyChip, { backgroundColor: colors.primarySoft }]}
                      onPress={handleCopyEmail}
                    >
                      <Text style={[styles.copyChipText, { color: colors.primary }]}>
                        {copiedEmail ? "Copied" : "Copy"}
                      </Text>
                    </Pressable>
                  ) : null}
                </View>

                <Pressable
                  style={[styles.modalPrimaryBtn, { backgroundColor: colors.primary }]}
                  onPress={handleHelpPress}
                >
                  <Ionicons name="send-outline" size={16} color="#FFFFFF" />
                  <Text style={styles.modalPrimaryBtnText}>Send Email</Text>
                </Pressable>
              </>
            )}
          </View>
        </View>
      </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: "#FFFFFF",
  },

  content: {
    paddingHorizontal: 20,
    paddingTop: 12,
    paddingBottom: 35,
  },

  title: {
    marginBottom: 18,
    color: "#1E2022",
    fontSize: 28,
    fontWeight: "700",
  },

  planCard: {
    padding: 18,
    marginBottom: 26,
    borderWidth: 1,
    borderColor: "#E2E8F0",
    borderRadius: 16,
    backgroundColor: "#F8FAFC",
  },

  planHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
  },

  planLabel: {
    color: "#2563EB",
    fontSize: 10,
    fontWeight: "800",
  },

  planName: {
    marginTop: 3,
    color: "#1E2022",
    fontSize: 20,
    fontWeight: "700",
  },

  percent: {
    color: "#64748B",
    fontSize: 13,
    fontWeight: "600",
  },

  progressBackground: {
    height: 8,
    marginTop: 16,
    overflow: "hidden",
    borderRadius: 4,
    backgroundColor: "#E2E8F0",
  },

  progress: {
    height: "100%",
    borderRadius: 4,
    backgroundColor: "#2563EB",
  },

  remaining: {
    marginTop: 10,
    color: "#64748B",
    fontSize: 12,
  },

  sectionLabel: {
    marginBottom: 4,
    color: "#94A3B8",
    fontSize: 11,
    fontWeight: "800",
  },

  settingsGroup: {
    marginTop: 4,
    marginBottom: 26,
    borderWidth: 1,
    borderColor: "#F1F5F9",
    borderRadius: 16,
    overflow: "hidden",
  },

  settingRow: {
    minHeight: 72,
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 14,
    borderBottomWidth: 1,
    borderBottomColor: "#F1F5F9",
    backgroundColor: "#FFFFFF",
  },

  pressed: {
    backgroundColor: "#F8FAFC",
  },

  iconContainer: {
    width: 40,
    height: 40,
    marginRight: 12,
    borderRadius: 11,
    justifyContent: "center",
    alignItems: "center",
    backgroundColor: "#F1F5F9",
  },

  settingText: {
    flex: 1,
  },

  settingTitle: {
    color: "#1E2022",
    fontSize: 14.5,
    fontWeight: "700",
  },

  settingSubtitle: {
    marginTop: 3,
    color: "#94A3B8",
    fontSize: 12,
  },

  memoriesHeader: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 10,
  },

  memoriesSubtitle: {
    color: "#64748B",
    fontSize: 12,
  },

  refreshButton: {
    width: 34,
    height: 34,
    borderRadius: 10,
    alignItems: "center",
    justifyContent: "center",
    borderWidth: 1,
    borderColor: "#E2E8F0",
    backgroundColor: "#F8FAFC",
  },

  errorText: {
    marginBottom: 10,
    color: "#DC2626",
    fontSize: 12.5,
  },

  emptyMemoriesBox: {
    padding: 22,
    borderWidth: 1,
    borderColor: "#E2E8F0",
    borderRadius: 16,
    backgroundColor: "#F8FAFC",
    alignItems: "center",
  },

  emptyMemoriesTitle: {
    marginTop: 8,
    color: "#1E2022",
    fontSize: 14.5,
    fontWeight: "700",
  },

  emptyMemoriesSub: {
    marginTop: 5,
    color: "#64748B",
    fontSize: 12.5,
    textAlign: "center",
    lineHeight: 18,
  },

  memoriesList: {
    borderWidth: 1,
    borderColor: "#F1F5F9",
    borderRadius: 16,
    backgroundColor: "#FFFFFF",
    overflow: "hidden",
  },

  memoryItem: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingVertical: 14,
    paddingHorizontal: 14,
    borderBottomWidth: 1,
    borderBottomColor: "#F1F5F9",
  },

  memoryInfo: {
    flex: 1,
    paddingRight: 12,
  },

  categoryBadge: {
    alignSelf: "flex-start",
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    marginBottom: 6,
  },

  categoryText: {
    fontSize: 10,
    fontWeight: "800",
  },

  memoryFact: {
    color: "#1E2022",
    fontSize: 14,
    lineHeight: 20,
    fontWeight: "500",
  },

  binButton: {
    width: 38,
    height: 38,
    borderRadius: 10,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "#FEF2F2",
  },

  binButtonPressed: {
    opacity: 0.7,
    transform: [{ scale: 0.95 }],
  },

  signOutButton: {
    flexDirection: "row",
    justifyContent: "center",
    alignItems: "center",
    marginTop: 26,
    paddingVertical: 14,
    borderRadius: 14,
    backgroundColor: "#FEF2F2",
  },

  signOutText: {
    marginLeft: 7,
    color: "#EF4444",
    fontSize: 14,
    fontWeight: "700",
  },

  modalOverlay: {
    flex: 1,
    justifyContent: "center",
    paddingHorizontal: 20,
  },

  modalSheet: {
    width: "100%",
    maxWidth: 460,
    alignSelf: "center",
    borderWidth: 1,
    borderRadius: 22,
    padding: 18,
  },

  modalHeader: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 14,
  },

  modalTitle: {
    fontSize: 18,
    fontWeight: "800",
  },

  modalClose: {
    width: 34,
    height: 34,
    borderRadius: 17,
    alignItems: "center",
    justifyContent: "center",
  },

  modalBox: {
    borderWidth: 1,
    borderRadius: 14,
    padding: 14,
    marginBottom: 12,
  },

  modalBoxTitle: {
    fontSize: 15,
    fontWeight: "700",
    marginTop: 2,
  },

  modalBoxText: {
    marginTop: 5,
    fontSize: 13,
    lineHeight: 19,
  },

  emailBox: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    borderWidth: 1,
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 12,
    marginTop: 14,
    marginBottom: 14,
  },

  emailText: {
    flex: 1,
    fontSize: 14,
    fontWeight: "700",
  },

  copyChip: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 8,
  },

  copyChipText: {
    fontSize: 12,
    fontWeight: "700",
  },

  modalPrimaryBtn: {
    height: 44,
    borderRadius: 12,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
  },

  modalPrimaryBtnText: {
    color: "#FFFFFF",
    fontSize: 14,
    fontWeight: "700",
  },
});
