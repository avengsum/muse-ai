import { createElement, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import * as WebBrowser from "expo-web-browser";
import { SafeAreaView } from "react-native-safe-area-context";
import { WebView } from "react-native-webview";
import { useAppTheme } from "../context/ThemeContext";

export function BrowserFrame({ url, interactive = false, height = 210 }) {
  if (Platform.OS === "web") {
    return createElement(
      "div",
      {
        style: {
          width: "100%",
          height: "100%",
          minHeight: height,
          overflow: "hidden",
          position: "relative",
          borderRadius: 12,
          backgroundColor: "#0F172A",
          pointerEvents: interactive ? "auto" : "none",
        },
      },
      createElement("iframe", {
        src: url,
        title: "Live browser",
        allow: "clipboard-read; clipboard-write",
        style: {
          width: "100%",
          height: "100%",
          border: 0,
          backgroundColor: "#FFFFFF",
          pointerEvents: interactive ? "auto" : "none",
        },
      })
    );
  }

  const scaleFactor = interactive ? "0.65" : "0.32";
  const desktopZoomOutJS =
    "(function() {" +
    "var meta = document.querySelector('meta[name=\"viewport\"]');" +
    "if (!meta) { meta = document.createElement('meta'); meta.name = 'viewport'; document.head.appendChild(meta); }" +
    "meta.content = 'width=1080, initial-scale=" +
    scaleFactor +
    ", maximum-scale=2.0, user-scalable=yes';" +
    "document.documentElement.style.zoom = '" +
    scaleFactor +
    "';" +
    "})(); true;";

  return (
    <View style={{ height, overflow: "hidden" }} pointerEvents={interactive ? "auto" : "none"}>
      <WebView
        source={{ uri: url }}
        style={{ height, backgroundColor: "#FFFFFF" }}
        injectedJavaScript={desktopZoomOutJS}
        scalesPageToFit
        javaScriptEnabled
        domStorageEnabled
        sharedCookiesEnabled
        thirdPartyCookiesEnabled
        keyboardDisplayRequiresUserAction={false}
      />
    </View>
  );
}

export default function LiveBrowserCard({
  browser,
  agentName = "Cooper",
  onTakeOver,
  onResume,
  onOpenSession,
  busy = false,
}) {
  const { colors } = useAppTheme();
  const [expanded, setExpanded] = useState(false);

  if (!browser) {
    return null;
  }

  const liveUrl = browser.live_view_url || browser.preview_url;
  const status = String(browser.status || "").toLowerCase();
  const isPausedForUser = status === "paused_for_user" || status === "paused";
  const isRunning = status === "running" || status === "pending";
  const isTransitioning = status === "starting" || status === "resuming";
  const isExpired = status === "expired";
  const showLiveFrame = Boolean(liveUrl) && (isRunning || isPausedForUser || isTransitioning);
  const previewHeight = isPausedForUser ? 420 : 220;

  async function openExternal() {
    if (!liveUrl) {
      return;
    }
    if (Platform.OS === "web") {
      window.open(liveUrl, "_blank", "noopener,noreferrer");
      return;
    }
    await WebBrowser.openBrowserAsync(liveUrl);
  }

  const statusLabel = isPausedForUser
    ? "Your turn • Interactive"
    : status === "resuming"
    ? `Handing back to ${agentName}...`
    : status === "starting"
    ? "Starting session..."
    : isExpired
    ? "Session expired"
    : status;

  return (
    <>
      <View
        style={[
          styles.card,
          {
            backgroundColor: colors.surface,
            borderColor: isPausedForUser ? "#F59E0B" : colors.border,
          },
        ]}
      >
        <View style={styles.header}>
          <View
            style={[
              styles.iconBox,
              {
                backgroundColor: isPausedForUser ? "#FEF3C7" : colors.primarySoft,
              },
            ]}
          >
            <Ionicons
              name={isPausedForUser ? "hand-left-outline" : "globe-outline"}
              size={18}
              color={isPausedForUser ? "#D97706" : colors.primary}
            />
          </View>

          <View style={styles.titleGroup}>
            <Text style={[styles.title, { color: colors.text }]}>
              {browser.task_title || "Live browser"}
            </Text>
            <Text
              style={[styles.subtitle, { color: colors.textSecondary }]}
              numberOfLines={1}
            >
              {statusLabel}
              {browser.last_known_url ? ` • ${browser.last_known_url}` : ""}
            </Text>
          </View>

          {(isRunning || isTransitioning || busy) && (
            <ActivityIndicator size="small" color={colors.primary} />
          )}
        </View>

        {(isPausedForUser || isExpired) && Boolean(browser.pause_reason) && (
          <View
            style={[
              styles.reasonBanner,
              {
                backgroundColor: isExpired ? colors.dangerSoft : "#FFFBEB",
                borderColor: isExpired ? colors.danger : "#FDE68A",
              },
            ]}
          >
            <Ionicons
              name="alert-circle-outline"
              size={15}
              color={isExpired ? colors.danger : "#B45309"}
            />
            <Text
              style={[
                styles.reasonText,
                { color: isExpired ? colors.danger : "#92400E" },
              ]}
            >
              {browser.pause_reason}
            </Text>
          </View>
        )}

        {showLiveFrame ? (
          <View
            style={[
              styles.previewBox,
              { height: previewHeight, borderColor: colors.border },
            ]}
          >
            <BrowserFrame
              url={liveUrl}
              interactive={isPausedForUser}
              height={previewHeight}
            />

            {!isPausedForUser && (
              <View style={styles.readOnlyShield} pointerEvents="auto">
                <View style={styles.readOnlyPill}>
                  <Ionicons name="lock-closed" size={11} color="#F8FAFC" />
                  <Text style={styles.readOnlyText}>
                    {isTransitioning
                      ? `${agentName} syncing...`
                      : `${agentName} is browsing • Read-only`}
                  </Text>
                </View>
              </View>
            )}
          </View>
        ) : null}

        {(isRunning || isPausedForUser || isExpired || showLiveFrame) && (
          <View style={styles.actionsRow}>
            {isRunning && onTakeOver ? (
              <Pressable
                style={[styles.primaryBtn, { backgroundColor: "#D97706" }]}
                onPress={() => onTakeOver(browser.id)}
                disabled={busy}
              >
                <Ionicons name="hand-left-outline" size={15} color="#FFFFFF" />
                <Text style={styles.primaryBtnText}>Take Over</Text>
              </Pressable>
            ) : null}

            {isPausedForUser && onResume ? (
              <Pressable
                style={[styles.primaryBtn, { backgroundColor: "#15803D" }]}
                onPress={() => onResume(browser.id)}
                disabled={busy}
              >
                <Ionicons name="checkmark-circle-outline" size={16} color="#FFFFFF" />
                <Text style={styles.primaryBtnText}>
                  Done — Resume {agentName}
                </Text>
              </Pressable>
            ) : null}

            {isExpired && onOpenSession ? (
              <Pressable
                style={[styles.primaryBtn, { backgroundColor: colors.primary }]}
                onPress={() => onOpenSession(browser.id)}
                disabled={busy}
              >
                <Ionicons name="refresh-outline" size={15} color="#FFFFFF" />
                <Text style={styles.primaryBtnText}>Reopen Live Browser</Text>
              </Pressable>
            ) : null}

            {showLiveFrame ? (
              <>
                <Pressable
                  style={[styles.iconActionBtn, { backgroundColor: colors.surfaceTertiary }]}
                  onPress={() => setExpanded(true)}
                  accessibilityLabel="Expand live browser"
                >
                  <Ionicons name="expand-outline" size={16} color={colors.text} />
                </Pressable>
                <Pressable
                  style={[styles.iconActionBtn, { backgroundColor: colors.surfaceTertiary }]}
                  onPress={openExternal}
                  accessibilityLabel="Open browser externally"
                >
                  <Ionicons name="open-outline" size={16} color={colors.text} />
                </Pressable>
              </>
            ) : null}
          </View>
        )}
      </View>

      <Modal
        visible={expanded && showLiveFrame}
        animationType="slide"
        onRequestClose={() => setExpanded(false)}
      >
        <SafeAreaView style={[styles.modalRoot, { backgroundColor: colors.background }]}>
          <View style={[styles.modalHeader, { borderBottomColor: colors.border }]}>
            <Text style={[styles.modalTitle, { color: colors.text }]} numberOfLines={1}>
              {isPausedForUser
                ? "Takeover active — enter details directly"
                : `${agentName} Live Browser`}
            </Text>
            <View style={styles.modalHeaderActions}>
              {isPausedForUser && onResume ? (
                <Pressable
                  style={[styles.modalResumeBtn, { backgroundColor: "#15803D" }]}
                  onPress={() => {
                    setExpanded(false);
                    onResume(browser.id);
                  }}
                >
                  <Text style={styles.modalResumeText}>Done — Resume {agentName}</Text>
                </Pressable>
              ) : isRunning && onTakeOver ? (
                <Pressable
                  style={[styles.modalResumeBtn, { backgroundColor: "#D97706" }]}
                  onPress={() => onTakeOver(browser.id)}
                >
                  <Text style={styles.modalResumeText}>Take Over</Text>
                </Pressable>
              ) : null}
              <Pressable
                style={[styles.iconActionBtn, { backgroundColor: colors.surfaceTertiary }]}
                onPress={() => setExpanded(false)}
              >
                <Ionicons name="close" size={20} color={colors.text} />
              </Pressable>
            </View>
          </View>

          <View style={styles.modalBody}>
            {liveUrl ? (
              <BrowserFrame
                url={liveUrl}
                interactive={isPausedForUser}
                height={560}
              />
            ) : null}
            {!isPausedForUser && (
              <View style={styles.readOnlyShield} pointerEvents="auto">
                <View style={styles.readOnlyPill}>
                  <Ionicons name="lock-closed" size={12} color="#F8FAFC" />
                  <Text style={styles.readOnlyText}>Read-only while {agentName} runs</Text>
                </View>
              </View>
            )}
          </View>
        </SafeAreaView>
      </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  card: {
    minWidth: 280,
    marginTop: 10,
    padding: 10,
    borderWidth: 1,
    borderRadius: 14,
  },
  header: {
    flexDirection: "row",
    alignItems: "center",
  },
  iconBox: {
    width: 34,
    height: 34,
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 10,
  },
  titleGroup: {
    flex: 1,
    marginLeft: 9,
    marginRight: 6,
  },
  title: {
    fontSize: 13,
    fontWeight: "800",
  },
  subtitle: {
    marginTop: 2,
    fontSize: 11,
  },
  reasonBanner: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    marginTop: 8,
    paddingHorizontal: 10,
    paddingVertical: 7,
    borderRadius: 10,
    borderWidth: 1,
  },
  reasonText: {
    flex: 1,
    fontSize: 12,
    fontWeight: "600",
    lineHeight: 16,
  },
  previewBox: {
    marginTop: 10,
    overflow: "hidden",
    borderRadius: 12,
    borderWidth: 1,
    backgroundColor: "#0F172A",
    position: "relative",
  },
  readOnlyShield: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    backgroundColor: "rgba(15, 23, 42, 0.14)",
    justifyContent: "flex-end",
    alignItems: "flex-start",
    padding: 8,
    zIndex: 10,
  },
  readOnlyPill: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 8,
    backgroundColor: "rgba(15, 23, 42, 0.78)",
  },
  readOnlyText: {
    color: "#F8FAFC",
    fontSize: 10.5,
    fontWeight: "700",
  },
  actionsRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    marginTop: 10,
  },
  primaryBtn: {
    flex: 1,
    height: 38,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 6,
    borderRadius: 10,
    paddingHorizontal: 12,
  },
  primaryBtnText: {
    color: "#FFFFFF",
    fontSize: 12,
    fontWeight: "800",
  },
  iconActionBtn: {
    width: 38,
    height: 38,
    borderRadius: 10,
    alignItems: "center",
    justifyContent: "center",
  },
  modalRoot: {
    flex: 1,
  },
  modalHeader: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderBottomWidth: 1,
    gap: 8,
  },
  modalTitle: {
    flex: 1,
    fontSize: 14,
    fontWeight: "700",
  },
  modalHeaderActions: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
  },
  modalResumeBtn: {
    paddingHorizontal: 12,
    height: 36,
    borderRadius: 9,
    alignItems: "center",
    justifyContent: "center",
  },
  modalResumeText: {
    color: "#FFFFFF",
    fontSize: 12,
    fontWeight: "800",
  },
  modalBody: {
    flex: 1,
    position: "relative",
    backgroundColor: "#0F172A",
  },
});
