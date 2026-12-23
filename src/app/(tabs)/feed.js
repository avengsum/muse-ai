import { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { Ionicons } from "@expo/vector-icons";
import * as Linking from "expo-linking";
import * as WebBrowser from "expo-web-browser";
import { router, useFocusEffect } from "expo-router";
import { SafeAreaView } from "react-native-safe-area-context";
import LiveBrowserCard from "../../components/LiveBrowserCard";
import SwipeToDeleteRow from "../../components/SwipeToDeleteRow";
import { useConversation } from "../../context/ConversationContext";
import { useAppTheme } from "../../context/ThemeContext";
import * as api from "../../services/api";

const FEED_CACHE_KEY = "cooper_dynamic_feed_v1";
const TWENTY_FOUR_HOURS_MS = 24 * 60 * 60 * 1000;

const fallbackBriefs = [
  {
    id: "brief-1",
    source: "Autonomous Web Research",
    category: "Deep Research",
    icon: "globe-outline",
    color: "#2563EB",
    background: "#EFF6FF",
    title: "Scan today's top tech & AI launches on the live web",
    summary:
      "Have Browser Specialist browse Hacker News and Product Hunt to compile today's top 5 launches with links.",
    prompt:
      "Use the browser to check today's top launches on Hacker News and Product Hunt, and summarize the top 5 with key takeaways.",
  },
  {
    id: "brief-2",
    source: "Workspace Sync",
    category: "Productivity",
    icon: "mail-outline",
    color: "#D97706",
    background: "#FFFBEB",
    title: "Triage unread emails & upcoming calendar events",
    summary:
      "Check your connected Gmail and Google Calendar to surface urgent threads and schedule conflicts.",
    prompt:
      "Check my unread Gmail messages and today's Google Calendar events, then give me a prioritized action plan.",
  },
  {
    id: "brief-3",
    source: "Food Specialist",
    category: "Dining",
    icon: "restaurant-outline",
    color: "#059669",
    background: "#ECFDF5",
    title: "Compare top-rated dinner options near you on Swiggy",
    summary:
      "Automatically check open restaurants, compare prices on your favorite dishes, and prepare a cart.",
    prompt:
      "Find the top 3 open restaurants near my saved Swiggy address, compare their best main course options under ₹500, and recommend the best one.",
  },
];

function getGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function extractDomain(url) {
  if (!url) return "news.ycombinator.com";
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "web";
  }
}

async function fetchDynamicDailyBriefs() {
  const dynamicItems = [];

  // 1. Fetch Top 3 Live Hacker News Stories (Zero API Key / Zero LLM Cost)
  try {
    const topRes = await fetch(
      "https://hacker-news.firebaseio.com/v0/topstories.json"
    );
    if (topRes.ok) {
      const ids = await topRes.json();
      const topIds = Array.isArray(ids) ? ids.slice(0, 3) : [];
      const stories = await Promise.all(
        topIds.map(async (id) => {
          const itemRes = await fetch(
            `https://hacker-news.firebaseio.com/v0/item/${id}.json`
          );
          return itemRes.ok ? itemRes.json() : null;
        })
      );

      stories.filter(Boolean).forEach((story, idx) => {
        const domain = extractDomain(story.url);
        const targetUrl =
          story.url || `https://news.ycombinator.com/item?id=${story.id}`;
        dynamicItems.push({
          id: `hn-${story.id || idx}`,
          source: `Hacker News • ${domain}`,
          category: "Trending Tech",
          icon: "flame-outline",
          color: "#EA580C",
          background: "#FFF7ED",
          title: story.title,
          summary: `${story.score || 0} points • ${
            story.descendants || 0
          } comments. Tap to have Cooper read and summarize the full article & key takeaways.`,
          prompt: `Use the browser to read "${story.title}" (${targetUrl}) and give me a concise summary with the key technical takeaways.`,
        });
      });
    }
  } catch {
    // Ignore network errors and continue
  }

  // 2. Fetch Top 2 Daily Tech/AI Articles from DEV.to Public API
  try {
    const devRes = await fetch(
      "https://dev.to/api/articles?top=1&per_page=2"
    );
    if (devRes.ok) {
      const articles = await devRes.json();
      if (Array.isArray(articles)) {
        articles.forEach((article, idx) => {
          dynamicItems.push({
            id: `dev-${article.id || idx}`,
            source: `DEV Community • ${
              article.user?.name || "Developer"
            }`,
            category: article.tag_list?.[0]
              ? `#${article.tag_list[0]}`
              : "Engineering",
            icon: "code-slash-outline",
            color: "#2563EB",
            background: "#EFF6FF",
            title: article.title,
            summary:
              article.description ||
              "Read and extract actionable insights from this trending developer post.",
            prompt: `Use the browser to read "${article.title}" at ${article.url} and summarize the main points and code examples.`,
          });
        });
      }
    }
  } catch {
    // Ignore network errors and continue
  }

  // 3. Append Daily Workspace & Dining Workflows
  const todayName = new Date().toLocaleDateString("en-US", {
    weekday: "long",
  });
  dynamicItems.push(
    {
      id: "daily-workspace",
      source: `${todayName} Workspace Sync`,
      category: "Productivity",
      icon: "mail-outline",
      color: "#D97706",
      background: "#FFFBEB",
      title: `Triage your ${todayName} unread emails & calendar schedule`,
      summary:
        "Check connected Gmail and Google Calendar to surface urgent threads and meeting conflicts.",
      prompt:
        "Check my unread Gmail messages and today's Google Calendar events, then give me a prioritized action plan.",
    },
    {
      id: "daily-food",
      source: "Food Specialist",
      category: "Dining",
      icon: "restaurant-outline",
      color: "#059669",
      background: "#ECFDF5",
      title: "Compare top-rated open restaurants near you on Swiggy",
      summary:
        "Automatically check open restaurants, compare prices on your favorite dishes, and prepare a cart.",
      prompt:
        "Find the top 3 open restaurants near my saved Swiggy address, compare their best main course options under ₹500, and recommend the best one.",
    }
  );

  return dynamicItems.length > 2 ? dynamicItems : fallbackBriefs;
}

export default function FeedScreen() {
  const { agentName = "Cooper" } = useConversation();
  const { colors } = useAppTheme();
  const [notifications, setNotifications] = useState([]);
  const [proactiveItems, setProactiveItems] = useState([]);
  const [pendingBrowserRuns, setPendingBrowserRuns] = useState([]);
  const [runningWork, setRunningWork] = useState([]);
  const [activeGoals, setActiveGoals] = useState([]);
  const [activeTakeoverRun, setActiveTakeoverRun] = useState(null);
  const [takeoverBusy, setTakeoverBusy] = useState(false);
  const [briefs, setBriefs] = useState(fallbackBriefs);
  const [wrapped, setWrapped] = useState(null);
  const [wrappedBusy, setWrappedBusy] = useState(false);
  const [lastUpdatedText, setLastUpdatedText] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [loadingBriefs, setLoadingBriefs] = useState(true);

  const loadPendingBrowser = useCallback(async () => {
    try {
      const [pending, proactive, latestWrapped, notes, activity, rules, tasks] = await Promise.all([
        typeof api.getPendingBrowserRuns === "function" ? api.getPendingBrowserRuns().catch(() => []) : [],
        typeof api.getProactiveFeed === "function" ? api.getProactiveFeed().catch(() => []) : [],
        typeof api.getLatestWrapped === "function" ? api.getLatestWrapped().catch(() => null) : null,
        typeof api.getNotifications === "function" ? api.getNotifications().catch(() => null) : null,
        typeof api.getFeedActivity === "function" ? api.getFeedActivity().catch(() => null) : null,
        typeof api.getStandingInstructions === "function" ? api.getStandingInstructions().catch(() => []) : [],
        typeof api.getTasks === "function" ? api.getTasks().catch(() => []) : [],
      ]);
      setPendingBrowserRuns(Array.isArray(pending) ? pending : []);
      if (Array.isArray(proactive)) setProactiveItems(proactive);
      if (latestWrapped) setWrapped(latestWrapped);
      if (Array.isArray(notes)) setNotifications(notes.slice(0, 5));

      const live = Array.isArray(activity?.running) ? [...activity.running] : [];
      const seenTaskIds = new Set(live.map((x) => x.task_id).filter(Boolean));
      if (Array.isArray(tasks)) {
        tasks.forEach((t) => {
          if (["pending", "running"].includes(t.last_run_status) && !seenTaskIds.has(t.id)) {
            live.push({ id: `task-${t.id}`, kind: "task", title: t.title, status: t.last_run_status, task_id: t.id });
          }
        });
      }
      setRunningWork(live);

      const monitors = [
        ...(Array.isArray(rules) ? rules.filter((r) => r.is_active).map((r) => ({ id: `rule-${r.id}`, label: r.title, sub: (r.sources || []).join(", ") || "monitor" })) : []),
        ...(Array.isArray(tasks) ? tasks.filter((t) => t.active).map((t) => ({ id: `sched-${t.id}`, label: t.title, sub: t.schedule })) : []),
      ];
      setActiveGoals(monitors);
    } catch {
      // Ignore errors
    }
  }, []);

  const loadFeed = useCallback(async (forceRefresh = false) => {
    try {
      await loadPendingBrowser();

      // Check 24-hour cache for dynamic daily briefings
      const now = Date.now();
      if (!forceRefresh) {
        try {
          const cachedRaw = await AsyncStorage.getItem(FEED_CACHE_KEY);
          if (cachedRaw) {
            const cached = JSON.parse(cachedRaw);
            if (
              cached &&
              cached.timestamp &&
              now - cached.timestamp < TWENTY_FOUR_HOURS_MS &&
              Array.isArray(cached.items) &&
              cached.items.length > 0
            ) {
              setBriefs(cached.items);
              setLastUpdatedText(
                new Date(cached.timestamp).toLocaleDateString(undefined, {
                  month: "short",
                  day: "numeric",
                })
              );
              setLoadingBriefs(false);
              return;
            }
          }
        } catch {
          // Cache read failed; fetch fresh below
        }
      }

      const freshBriefs = await fetchDynamicDailyBriefs();
      setBriefs(freshBriefs);
      setLastUpdatedText("Today");

      try {
        await AsyncStorage.setItem(
          FEED_CACHE_KEY,
          JSON.stringify({
            timestamp: now,
            items: freshBriefs,
          })
        );
      } catch {
        // Ignore storage write error
      }
    } catch {
      // Ignore errors
    } finally {
      setLoadingBriefs(false);
      setRefreshing(false);
    }
  }, [loadPendingBrowser]);

  useEffect(() => {
    const initialLoad = setTimeout(() => loadFeed(false), 0);
    return () => clearTimeout(initialLoad);
  }, [loadFeed]);

  useFocusEffect(
    useCallback(() => {
      loadPendingBrowser();
    }, [loadPendingBrowser])
  );

  async function handleOpenActionNeeded(runItem) {
    if (!runItem || takeoverBusy) {
      return;
    }
    setTakeoverBusy(true);
    try {
      const fresh = await api.openBrowserRun(runItem.id);
      setActiveTakeoverRun({
        ...runItem,
        ...fresh,
        task_title: runItem.task_title || fresh.task_title,
      });
      await loadPendingBrowser();
    } catch (error) {
      setActiveTakeoverRun(runItem);
      console.warn(error);
    } finally {
      setTakeoverBusy(false);
    }
  }

  async function handleResumeActionNeeded(runId) {
    if (!runId || takeoverBusy) {
      return;
    }
    setTakeoverBusy(true);
    try {
      const updated = await api.resumeBrowserRun(runId);
      if (["paused_for_user", "paused"].includes(updated.status)) {
        setActiveTakeoverRun((prev) => ({ ...(prev || {}), ...updated }));
        return;
      }
      setActiveTakeoverRun(null);
      await loadPendingBrowser();
      setTimeout(() => loadFeed(false), 2000);
    } catch (error) {
      console.warn(error);
    } finally {
      setTakeoverBusy(false);
    }
  }

  function launchPrompt(promptText) {
    router.navigate({
      pathname: "/(tabs)/chat",
      params: { prefill: promptText },
    });
  }

  function handleOpenProactiveItem(item) {
    if (!item.is_read && typeof api.markProactiveFeedRead === "function") {
      setProactiveItems((curr) =>
        curr.map((row) => (row.id === item.id ? { ...row, is_read: true } : row))
      );
      api.markProactiveFeedRead(item.id).catch(() => {});
    }
    if (item.item_type === "wrapped") {
      router.push("/wrapped");
      return;
    }
    if (item.conversation_id) {
      router.navigate({
        pathname: "/(tabs)/chat",
        params: {
          conversation_id: item.conversation_id,
          highlight_message_id: item.message_id ? String(item.message_id) : "",
        },
      });
      return;
    }
    launchPrompt(`Tell me more about this update: "${item.title} - ${item.body}"`);
  }

  async function handleDeleteNotification(notificationId) {
    setNotifications((curr) => curr.filter((n) => n.id !== notificationId));
    try {
      if (typeof api.deleteNotification === "function") {
        await api.deleteNotification(notificationId);
      }
      if (typeof api.getNotifications === "function") {
        const refreshed = await api.getNotifications();
        if (Array.isArray(refreshed)) {
          setNotifications(refreshed.slice(0, 5));
        }
      }
    } catch {
      loadPendingBrowser();
    }
  }

  async function handleDeleteProactiveItem(itemId) {
    setProactiveItems((curr) => curr.filter((item) => item.id !== itemId));
    try {
      if (typeof api.deleteProactiveFeedItem === "function") {
        await api.deleteProactiveFeedItem(itemId);
      }
    } catch {
      loadPendingBrowser();
    }
  }

  async function handleWrappedAction(forceRefresh = false) {
    if (wrappedBusy) return;
    if (wrapped && !wrapped.gmail_connected) {
      setWrappedBusy(true);
      try {
        const callbackUrl = Linking.createURL("/wrapped");
        const conn = await api.connectTool("gmail", callbackUrl);
        if (Platform.OS === "web") {
          window.location.assign(conn.redirect_url);
          return;
        }
        const res = await WebBrowser.openAuthSessionAsync(conn.redirect_url, callbackUrl);
        if (res.type === "success") {
          const fresh = await api.generateWrapped({ force: true });
          setWrapped(fresh);
          if (fresh?.status === "ready") router.push("/wrapped");
        }
      } catch (err) {
        console.warn(err);
      } finally {
        setWrappedBusy(false);
      }
      return;
    }

    if (!forceRefresh && wrapped?.status === "ready" && wrapped.cards?.length > 0) {
      router.push({ pathname: "/wrapped", params: { report_id: wrapped.id } });
      return;
    }

    setWrappedBusy(true);
    try {
      const fresh = await api.generateWrapped({ force: true });
      setWrapped(fresh);
      if (fresh?.status === "ready") {
        router.push({ pathname: "/wrapped", params: { report_id: fresh.id } });
      }
    } catch (err) {
      console.warn(err);
    } finally {
      setWrappedBusy(false);
    }
  }

  const approvalItems = proactiveItems.filter((item) => item.item_type === "staged_action");
  const updateItems = proactiveItems.filter((item) => item.item_type !== "staged_action");
  const totalApprovals = approvalItems.length + pendingBrowserRuns.length;

  function renderProactiveRow(item) {
    const isDigest = item.item_type === "morning_digest";
    const isStaged = item.item_type === "staged_action";
    const isHigh = item.priority === "high";
    const accent = isDigest ? colors.primary : isHigh ? "#DC2626" : isStaged ? "#D97706" : colors.primary;
    return (
      <SwipeToDeleteRow key={`pro-${item.id}`} onDelete={() => handleDeleteProactiveItem(item.id)}>
        <Pressable
          style={[
            styles.proactiveCard,
            {
              backgroundColor: isDigest ? colors.primarySoft : colors.surfaceSecondary,
              borderColor: item.is_read ? colors.border : accent,
            },
          ]}
          onPress={() => handleOpenProactiveItem(item)}
        >
          <View style={styles.proactiveTopRow}>
            <Text style={[styles.proactiveBadge, { color: accent }]}>
              {isDigest
                ? "MORNING BRIEFING"
                : isStaged
                ? "READY FOR APPROVAL"
                : `${String(item.priority || "alert").toUpperCase()} • ${String(item.source || agentName).toUpperCase()}`}
            </Text>
            {!item.is_read ? <View style={[styles.unreadDot, { backgroundColor: accent }]} /> : null}
          </View>
          <Text style={[styles.featuredTitle, { color: colors.text }]}>{item.title}</Text>
          <Text style={[styles.activityBody, { color: colors.textSecondary }]} numberOfLines={isDigest ? 8 : 3}>
            {item.body}
          </Text>
          {isStaged ? (
            <View style={[styles.reviewCta, { backgroundColor: accent }]}>
              <Text style={styles.reviewCtaText}>Review & Approve →</Text>
            </View>
          ) : null}
        </Pressable>
      </SwipeToDeleteRow>
    );
  }

  return (
    <>
    <ScrollView
      style={[styles.container, { backgroundColor: colors.background }]}
      contentContainerStyle={styles.content}
      showsVerticalScrollIndicator={false}
      refreshControl={
        <RefreshControl
          refreshing={refreshing}
          tintColor={colors.primary}
          colors={[colors.primary]}
          onRefresh={() => {
            setRefreshing(true);
            loadFeed(true);
          }}
        />
      }
    >
      <View style={styles.titleWrapper}>
        <Text style={[styles.title, { color: colors.text }]}>{getGreeting()} 👋</Text>
        <Text style={[styles.subtitle, { color: colors.textSecondary }]}>
          {activeGoals.length > 0
            ? `${agentName} is monitoring ${activeGoals.length} active ${activeGoals.length === 1 ? "item" : "items"}.`
            : `${agentName}'s Home — approvals, active work & updates.`}
        </Text>
        {(totalApprovals > 0 || runningWork.length > 0) && (
          <View style={styles.summaryPillsRow}>
            {totalApprovals > 0 ? (
              <View style={[styles.summaryPill, { backgroundColor: "#FEF3C7" }]}>
                <Text style={[styles.summaryPillText, { color: "#B45309" }]}>
                  {totalApprovals} needs approval
                </Text>
              </View>
            ) : null}
            {runningWork.length > 0 ? (
              <View style={[styles.summaryPill, { backgroundColor: colors.primarySoft }]}>
                <Text style={[styles.summaryPillText, { color: colors.primary }]}>
                  {runningWork.length} running now
                </Text>
              </View>
            ) : null}
          </View>
        )}
      </View>

      {totalApprovals > 0 && (
        <View style={styles.sectionBlock}>
          <Text style={[styles.sectionHeader, { color: "#D97706" }]}>
            NEEDS YOUR APPROVAL ({totalApprovals})
          </Text>
          {approvalItems.slice(0, 8).map(renderProactiveRow)}
          {pendingBrowserRuns.map((item) => (
            <View
              key={String(item.id)}
              style={[
                styles.actionNeededCard,
                {
                  backgroundColor: colors.surfaceSecondary,
                  borderColor: "#F59E0B",
                },
              ]}
            >
              <View style={styles.actionNeededHeader}>
                <View style={styles.actionNeededIcon}>
                  <Ionicons name="hand-left-outline" size={20} color="#D97706" />
                </View>
                <View style={styles.featuredText}>
                  <Text style={styles.actionBadgeText}>
                    {item.status === "expired"
                      ? "SESSION EXPIRED • RESTORABLE"
                      : "HUMAN TAKEOVER REQUIRED"}
                  </Text>
                  <Text style={[styles.featuredTitle, { color: colors.text }]}>
                    {item.task_title || "Browser Workflow Paused"}
                  </Text>
                </View>
              </View>

              <Text style={[styles.activityBody, { color: colors.textSecondary }]}>
                {item.pause_reason ||
                  "Sign in, enter verification, or complete checkout in the live browser."}
              </Text>

              {Boolean(item.last_known_url) && (
                <Text
                  style={[styles.actionUrlText, { color: colors.textMuted }]}
                  numberOfLines={1}
                >
                  {item.last_known_url}
                </Text>
              )}

              <Pressable
                style={[styles.actionTakeoverBtn, takeoverBusy && { opacity: 0.7 }]}
                onPress={() => handleOpenActionNeeded(item)}
                disabled={takeoverBusy}
              >
                {takeoverBusy && activeTakeoverRun?.id === item.id ? (
                  <ActivityIndicator size="small" color="#FFFFFF" />
                ) : (
                  <>
                    <Ionicons name="globe-outline" size={16} color="#FFFFFF" />
                    <Text style={styles.actionTakeoverBtnText}>
                      Open Live Browser
                    </Text>
                  </>
                )}
              </Pressable>
            </View>
          ))}
        </View>
      )}

      {runningWork.length > 0 && (
        <View style={styles.sectionBlock}>
          <Text style={[styles.sectionHeader, { color: colors.primary }]}>
            CURRENTLY WORKING ({runningWork.length})
          </Text>
          {runningWork.map((job) => (
            <Pressable
              key={String(job.id)}
              style={[
                styles.workingCard,
                { backgroundColor: colors.surfaceSecondary, borderColor: colors.border },
              ]}
              onPress={() =>
                job.conversation_id
                  ? router.navigate({
                      pathname: "/(tabs)/chat",
                      params: { conversation_id: job.conversation_id },
                    })
                  : router.navigate("/(tabs)/tasks")
              }
            >
              <ActivityIndicator size="small" color={colors.primary} />
              <View style={styles.featuredText}>
                <Text style={[styles.featuredTitle, { color: colors.text }]} numberOfLines={1}>
                  {job.title}
                </Text>
                <Text style={[styles.activityBody, { color: colors.textSecondary }]}>
                  {job.kind === "chat" ? "Active chat run" : "Scheduled routine"} • {job.status}
                </Text>
              </View>
              <Ionicons name="chevron-forward" size={16} color={colors.textMuted} />
            </Pressable>
          ))}
        </View>
      )}

      {updateItems.length > 0 && (
        <View style={styles.sectionBlock}>
          <Text style={[styles.sectionHeader, { color: colors.primary }]}>
            IMPORTANT UPDATES ({updateItems.filter((i) => !i.is_read).length} UNREAD)
          </Text>
          {updateItems.slice(0, 8).map(renderProactiveRow)}
        </View>
      )}

      {notifications.length > 0 && (
        <View style={styles.sectionBlock}>
          <Text style={[styles.sectionHeader, { color: colors.textMuted }]}>
            RECENT AGENT ACTIVITY ({notifications.length}/5)
          </Text>
          {notifications.slice(0, 5).map((note) => (
            <SwipeToDeleteRow
              key={String(note.id)}
              onDelete={() => handleDeleteNotification(note.id)}
            >
              <View
                style={[
                  styles.activityCard,
                  { backgroundColor: colors.surfaceSecondary, borderColor: colors.border },
                ]}
              >
                <View style={[styles.featuredIcon, { backgroundColor: colors.primarySoft }]}>
                  <Ionicons
                    name={
                      note.kind === "error"
                        ? "alert-circle-outline"
                        : "checkmark-done-circle-outline"
                    }
                    size={22}
                    color={note.kind === "error" ? colors.danger : colors.primary}
                  />
                </View>
                <View style={styles.featuredText}>
                  <Text style={[styles.featuredTitle, { color: colors.text }]}>{note.title}</Text>
                  <Text style={[styles.activityBody, { color: colors.textSecondary }]} numberOfLines={3}>
                    {note.body}
                  </Text>
                </View>
              </View>
            </SwipeToDeleteRow>
          ))}
        </View>
      )}

      <View style={styles.sectionBlock}>
        <View style={styles.briefsHeaderRow}>
          <Text style={[styles.sectionHeader, { color: colors.textMuted }]}>
            MONITORING & GOALS ({activeGoals.length})
          </Text>
          <Pressable onPress={() => router.navigate("/(tabs)/tasks")}>
            <Text style={[styles.manageLink, { color: colors.primary }]}>Manage →</Text>
          </Pressable>
        </View>
        {activeGoals.length > 0 ? (
          activeGoals.slice(0, 4).map((g) => (
            <Pressable
              key={g.id}
              style={[
                styles.monitorRow,
                { backgroundColor: colors.surfaceSecondary, borderColor: colors.border },
              ]}
              onPress={() => router.navigate("/(tabs)/tasks")}
            >
              <Ionicons name="radio-outline" size={16} color={colors.primary} />
              <View style={styles.featuredText}>
                <Text style={[styles.featuredTitle, { color: colors.text }]} numberOfLines={1}>
                  {g.label}
                </Text>
                <Text style={[styles.activityBody, { color: colors.textSecondary }]} numberOfLines={1}>
                  {g.sub}
                </Text>
              </View>
            </Pressable>
          ))
        ) : (
          <Pressable
            style={[
              styles.monitorRow,
              { backgroundColor: colors.surfaceSecondary, borderColor: colors.border },
            ]}
            onPress={() => router.navigate("/(tabs)/tasks")}
          >
            <Ionicons name="add-circle-outline" size={18} color={colors.primary} />
            <Text style={[styles.activityBody, { color: colors.textSecondary, marginTop: 0 }]}>
              Set standing watches or routines in Tasks
            </Text>
          </Pressable>
        )}
      </View>

      {wrapped ? (
        <View style={styles.wrappedCard}>
          <View style={styles.wrappedTopRow}>
            <View style={styles.wrappedBadge}>
              <Ionicons name="sparkles" size={12} color="#F97316" />
              <Text style={styles.wrappedBadgeText}>
                SPEND & HABIT RECAP • {String(wrapped.period_label || "LAST 2 DAYS").toUpperCase()}
              </Text>
            </View>
            {wrapped.status === "ready" ? (
              <Pressable onPress={() => handleWrappedAction(true)} disabled={wrappedBusy}>
                <Ionicons name="refresh" size={16} color="rgba(255,255,255,0.75)" />
              </Pressable>
            ) : null}
          </View>

          <Text style={styles.wrappedTitle}>
            {!wrapped.gmail_connected
              ? "See where your money & hours really went"
              : wrapped.status === "ready"
              ? wrapped.persona_title || `Your ${wrapped.period_label || "Recent"} Recap Is Ready`
              : `Build Your ${wrapped.period_label || "Recent"} Recap`}
          </Text>
          <Text style={styles.wrappedBody} numberOfLines={2}>
            {!wrapped.gmail_connected
              ? `Connect Gmail so ${agentName} can turn your receipts, food orders & calendar invites into 4 shareable insight cards (amounts blurrable).`
              : wrapped.status === "ready" && wrapped.cards?.[0]
              ? wrapped.cards[0].headline
              : wrapped.error || `${agentName} crunches your recent Gmail receipts, food orders & calendar hours into 4–5 shareable story cards.`}
          </Text>

          <Pressable
            style={[styles.wrappedCta, wrappedBusy && { opacity: 0.7 }]}
            onPress={() => handleWrappedAction(false)}
            disabled={wrappedBusy}
          >
            {wrappedBusy ? (
              <ActivityIndicator size="small" color="#FFFFFF" />
            ) : (
              <>
                <Ionicons
                  name={!wrapped.gmail_connected ? "mail-outline" : wrapped.status === "ready" ? "play-circle" : "flash"}
                  size={17}
                  color="#FFFFFF"
                />
                <Text style={styles.wrappedCtaText}>
                  {!wrapped.gmail_connected
                    ? "Connect Gmail to Unlock Recap"
                    : wrapped.status === "ready"
                    ? `View Recap Story (${wrapped.cards.length} Cards)`
                    : "Generate My Recap"}
                </Text>
              </>
            )}
          </Pressable>
        </View>
      ) : null}

      <View style={styles.briefsHeaderRow}>
        <Text style={[styles.sectionHeader, { color: colors.textMuted }]}>
          DAILY BRIEFINGS {lastUpdatedText ? `• ${lastUpdatedText}` : ""}
        </Text>
        {loadingBriefs && (
          <ActivityIndicator
            size="small"
            color={colors.primary}
            style={{ marginRight: 20 }}
          />
        )}
      </View>

      {briefs.map((item, index) => (
        <View key={item.id}>
          <Pressable
            style={styles.newsRow}
            onPress={() => launchPrompt(item.prompt)}
          >
            <View style={[styles.icon, { backgroundColor: item.background }]}>
              <Ionicons name={item.icon} size={20} color={item.color} />
            </View>
            <View style={styles.newsContent}>
              <View style={styles.metaRow}>
                <Text style={[styles.source, { color: colors.textSecondary }]}>{item.source}</Text>
              </View>
              <Text style={[styles.newsTitle, { color: colors.text }]}>{item.title}</Text>
              <Text style={[styles.summary, { color: colors.textSecondary }]}>{item.summary}</Text>
              <View style={styles.footerRow}>
                <View
                  style={[styles.category, { backgroundColor: item.background }]}
                >
                  <Text style={[styles.categoryText, { color: item.color }]}>
                    {item.category}
                  </Text>
                </View>
                <Text style={[styles.runAction, { color: colors.primary }]}>Ask {agentName} →</Text>
              </View>
            </View>
          </Pressable>
          {index < briefs.length - 1 ? (
            <View style={[styles.divider, { backgroundColor: colors.divider }]} />
          ) : null}
        </View>
      ))}
    </ScrollView>

    <Modal
      visible={Boolean(activeTakeoverRun)}
      animationType="slide"
      onRequestClose={() => setActiveTakeoverRun(null)}
    >
      <SafeAreaView style={[styles.modalRoot, { backgroundColor: colors.background }]}>
        <View style={[styles.modalHeader, { borderBottomColor: colors.border }]}>
          <View style={{ flex: 1 }}>
            <Text style={styles.actionBadgeText}>ACTION NEEDED</Text>
            <Text style={[styles.modalTitle, { color: colors.text }]} numberOfLines={1}>
              {activeTakeoverRun?.task_title || "Complete Browser Step"}
            </Text>
          </View>
          <Pressable
            style={[styles.modalCloseBtn, { backgroundColor: colors.surfaceTertiary }]}
            onPress={() => setActiveTakeoverRun(null)}
          >
            <Ionicons name="close" size={20} color={colors.text} />
          </Pressable>
        </View>

        <ScrollView contentContainerStyle={{ padding: 14 }}>
          {activeTakeoverRun ? (
            <LiveBrowserCard
              browser={activeTakeoverRun}
              agentName={agentName}
              busy={takeoverBusy}
              onResume={handleResumeActionNeeded}
              onOpenSession={() => handleOpenActionNeeded(activeTakeoverRun)}
            />
          ) : null}
        </ScrollView>
      </SafeAreaView>
    </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#FFFFFF" },
  content: { paddingBottom: 24 },
  titleWrapper: { paddingHorizontal: 20, paddingTop: 12, paddingBottom: 14 },
  title: {
    color: "#1E2022",
    fontSize: 28,
    fontWeight: "700",
    letterSpacing: -0.5,
  },
  subtitle: {
    marginTop: 4,
    color: "#64748B",
    fontSize: 14,
    lineHeight: 20,
    fontWeight: "500",
  },
  sectionBlock: { marginBottom: 12 },
  briefsHeaderRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },
  sectionHeader: {
    paddingHorizontal: 20,
    marginTop: 6,
    marginBottom: 8,
    color: "#94A3B8",
    fontSize: 11,
    fontWeight: "800",
    letterSpacing: 0.6,
  },
  activityCard: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: 12,
    padding: 14,
    borderWidth: 1,
    borderColor: "#E2E8F0",
    borderRadius: 12,
    backgroundColor: "#F8FAFC",
  },
  featuredIcon: {
    width: 40,
    height: 40,
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 10,
    backgroundColor: "#EFF6FF",
  },
  featuredText: { flex: 1 },
  featuredTitle: {
    color: "#1E2022",
    fontSize: 14.5,
    lineHeight: 20,
    fontWeight: "700",
  },
  activityBody: {
    marginTop: 4,
    color: "#64748B",
    fontSize: 13,
    lineHeight: 18,
  },
  newsRow: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: 14,
    paddingHorizontal: 20,
    paddingVertical: 18,
  },
  icon: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
    borderRadius: 12,
  },
  newsContent: { flex: 1 },
  metaRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    marginBottom: 5,
  },
  source: { color: "#64748B", fontSize: 12, fontWeight: "800" },
  newsTitle: {
    color: "#1E2022",
    fontSize: 16,
    lineHeight: 22,
    fontWeight: "700",
    letterSpacing: -0.2,
  },
  summary: { marginTop: 6, color: "#64748B", fontSize: 14, lineHeight: 20 },
  footerRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 12,
    marginTop: 11,
  },
  category: { paddingHorizontal: 9, paddingVertical: 5, borderRadius: 8 },
  categoryText: { fontSize: 11, fontWeight: "800" },
  runAction: { color: "#2563EB", fontSize: 12.5, fontWeight: "700" },
  divider: { height: 1, marginHorizontal: 20, backgroundColor: "#F1F5F9" },
  actionNeededCard: {
    marginHorizontal: 20,
    marginBottom: 10,
    padding: 14,
    borderWidth: 1.5,
    borderRadius: 14,
  },
  actionNeededHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: 11,
  },
  actionNeededIcon: {
    width: 38,
    height: 38,
    borderRadius: 10,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "#FEF3C7",
  },
  actionBadgeText: {
    color: "#D97706",
    fontSize: 10,
    fontWeight: "800",
    letterSpacing: 0.5,
  },
  actionUrlText: {
    marginTop: 5,
    fontSize: 11.5,
  },
  actionTakeoverBtn: {
    marginTop: 11,
    height: 38,
    borderRadius: 10,
    backgroundColor: "#D97706",
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 6,
  },
  actionTakeoverBtnText: {
    color: "#FFFFFF",
    fontSize: 12.5,
    fontWeight: "800",
  },
  modalRoot: { flex: 1 },
  modalHeader: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderBottomWidth: 1,
    gap: 10,
  },
  modalTitle: {
    marginTop: 2,
    fontSize: 16,
    fontWeight: "700",
  },
  modalCloseBtn: {
    width: 38,
    height: 38,
    borderRadius: 10,
    alignItems: "center",
    justifyContent: "center",
  },
  proactiveCard: {
    padding: 14,
    borderWidth: 1.5,
    borderRadius: 12,
  },
  proactiveTopRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 4,
  },
  proactiveBadge: { fontSize: 10, fontWeight: "800", letterSpacing: 0.5 },
  unreadDot: { width: 8, height: 8, borderRadius: 4 },
  reviewCta: {
    alignSelf: "flex-start",
    marginTop: 10,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
  },
  reviewCtaText: { color: "#FFFFFF", fontSize: 11.5, fontWeight: "800" },
  wrappedCard: {
    marginHorizontal: 20,
    marginBottom: 16,
    padding: 16,
    borderRadius: 18,
    backgroundColor: "#171126",
    borderWidth: 1,
    borderColor: "rgba(249,115,22,0.35)",
  },
  wrappedTopRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 8,
  },
  wrappedBadge: {
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 8,
    backgroundColor: "rgba(249,115,22,0.16)",
  },
  wrappedBadgeText: { color: "#F97316", fontSize: 10, fontWeight: "800", letterSpacing: 0.6 },
  wrappedTitle: { color: "#FFFFFF", fontSize: 18, fontWeight: "800", lineHeight: 24 },
  wrappedBody: { marginTop: 6, color: "#CBD5E1", fontSize: 13.5, lineHeight: 19 },
  wrappedCta: {
    marginTop: 14,
    height: 42,
    borderRadius: 12,
    backgroundColor: "#F97316",
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 7,
  },
  wrappedCtaText: { color: "#FFFFFF", fontSize: 13.5, fontWeight: "800" },
  summaryPillsRow: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 10 },
  summaryPill: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 999 },
  summaryPillText: { fontSize: 11.5, fontWeight: "800" },
  workingCard: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    marginHorizontal: 20,
    marginBottom: 8,
    padding: 13,
    borderWidth: 1,
    borderRadius: 12,
  },
  monitorRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    marginHorizontal: 20,
    marginBottom: 8,
    paddingHorizontal: 13,
    paddingVertical: 11,
    borderWidth: 1,
    borderRadius: 12,
  },
  manageLink: { paddingRight: 20, fontSize: 12, fontWeight: "700" },
});
